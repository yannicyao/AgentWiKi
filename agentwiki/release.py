"""Publish confirmed articles, and suppress invalid material independently."""
from pathlib import Path

from . import history
from .core import (body_files, conflict, digest, encoded, files_in, load, now,
                   read, reading_dir, record, require, sha, version)
from .workflow import current_candidate, lookup


def transition(target, previous, desired):
    old = {target / k: v for k, v in previous.items()}
    changes = {p: None for p in old}
    changes.update({target / k: v for k, v in desired.items()})
    before = {p: sha(old[p]) if p in old else None for p in changes}
    return before, changes


def verified_reading(cat, aid):
    art = read(cat.articles[aid] / "article.json", "article")
    folder = reading_dir(art["read_path"])
    row = cat.db.execute("SELECT digest FROM reading WHERE article_id=?", (aid,)).fetchone()
    if not row:
        conflict(not files_in(folder), f"目标目录有改动 {folder}")
        return folder, {}
    files = body_files(folder, reading=True)
    conflict(digest(cat.latest[aid][1], files) == row[0], f"当前成品已变化 {folder}")
    return folder, files


def publish(cat, args):
    mid = args.manuscript
    candidate = lookup(cat.manuscripts, mid)
    if candidate.parent.name == "releases":
        m = read(candidate / "manuscript.json", "manuscript")
        conflict(args.digest == m["digest"], "请求摘要与已发布稿件不符")
        return dict(read(candidate / "release.json", "release"), version=candidate.name, reused=True)
    candidate, m, body = current_candidate(cat, mid, args.digest)
    approval = candidate / "approval.json"
    require(approval.is_file(), "缺少本人的明确确认记录", "NOT_CONFIRMED", 3)
    aid = m["article_id"]
    article = cat.articles[aid]
    work = article / "drafts/work"
    seq = m["base_seq"] + 1
    dest = article / "releases" / version(seq)
    conflict(not dest.exists(), f"版本已存在 {dest}")
    target, old = verified_reading(cat, aid)
    before, changes = transition(target, old, body)
    parent = history.head()
    first = history.commit(parent, changes, f"发布 {aid} {version(seq)} 正文及附件")
    conflict(history.historical(first, target) == body, "Git 正文与候选稿不一致")
    release = record("release", article_id=aid, seq=seq, manuscript_id=mid, released_at=now(),
                     git_commit=first, git_path=str(target / "README.md"))
    extra = {dest / "release.json": encoded(release)}
    for path in [candidate / "manuscript.json", approval, *candidate.glob("reviews/*.json")]:
        extra[dest / path.relative_to(candidate)] = path.read_bytes()
    before.update({p: None for p in extra})
    # Only file records directly referenced by this article are part of the commit.
    dependencies = {article / "article.json"}
    for decision in m["decisions"]:
        dependencies.update(cat.inputs[decision["acquisition_id"]])
    for path in dependencies:
        extra[path] = path.read_bytes()
        before[path] = sha(extra[path])

    # Retire only known draft files. Leave unrelated notes exactly where they are.
    for folder in (candidate, work):
        paths = [folder / name for name in body] + [folder / "base.json"]
        if folder == candidate:
            paths += [folder / "manuscript.json", approval, *folder.glob("reviews/*.json")]
        else:
            paths += [folder / "prepared.json", folder / "decisions.json"]
        for path in paths:
            before[path] = history.fingerprint(path)
            extra[path] = None
    final = history.commit(first, extra, f"保存 {aid} {version(seq)} 发布依据")
    current_candidate(cat, mid, args.digest)
    conflict(read(approval, "approval")["digest"] == args.digest, "确认稿件已变化")
    conflict(verified_reading(cat, aid) == (target, old), "阅读入口已变化")
    history.install(parent, final, before, changes | extra, args.operation)
    return dict(release, version=version(seq), reused=False)


def event(cat, args):
    aid = args.article
    r, m = lookup(cat.latest, aid)
    seq = r["seq"]
    conflict(version(seq) == args.version, "只能处理当前版本")
    previous = cat.events.get((aid, seq), [])
    data = load(Path(args.record))
    require(isinstance(data, dict) and set(data) == {"kind", "affected", "reason", "evidence"},
            "事件文件需要 kind、affected、reason、evidence")
    key = len(previous) + 1
    if previous and all(previous[-1][k] == v for k, v in data.items()):
        return dict(previous[-1], reused=True)
    conflict(not previous or previous[-1]["kind"] == "partial", "该版本已退出查阅")
    target, old = verified_reading(cat, aid)
    desired = {}
    if data["kind"] == "partial":
        require(args.remove_text, "局部失效需要 --remove-text 指定要移除的完整段落")
        text = old["README.md"].decode()
        removed = Path(args.remove_text).read_text(encoding="utf-8").strip()
        paragraphs = text.split("\n\n")
        matches = [i for i, p in enumerate(paragraphs) if p.strip() == removed]
        require(removed and len(matches) == 1, "移除内容须精确匹配唯一的完整段落")
        paragraphs.pop(matches[0])
        result = "\n\n".join(paragraphs)
        require(result.strip(), "不可移除全部正文，请使用整篇失效")
        desired = dict(old, **{"README.md": result.encode()})
        for asset in args.remove_asset:
            require(asset.startswith("assets/") and asset in desired and asset not in result,
                    f"附件不存在或仍被引用 {asset}")
            del desired[asset]
    e = record("event", article_id=aid, seq=seq, event_no=key, occurred_at=now(),
               read_digest=digest(m, desired) if desired else None, **data)
    path = cat.articles[aid] / "events" / version(seq) / f"{key}.json"
    before, changes = transition(target, old, desired)
    before[path] = None
    changes[path] = encoded(e)
    parent = history.head()
    new = history.commit(parent, changes, f"记录 {aid} {args.version} {e['kind']}")
    history.install(parent, new, before, changes, args.operation)
    return e
