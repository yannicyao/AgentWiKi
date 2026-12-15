"""Acquisition, preparation, review and user confirmation."""
import difflib
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from . import history
from .core import (ARTICLES, SOURCES, body_files, component, conflict, digest, load,
                   next_id, now, read, reading_dir, record, require, sha, write)


def lookup(items, key):
    require(key in items, f"未找到 {key}", "NOT_FOUND")
    return items[key]


def ingest(cat, args):
    if args.source:
        folder = lookup(cat.sources, args.source)
        src = read(folder / "source.json", "source")
    else:
        require(args.kind and args.title, "新来源需要 --kind 和 --title")
        sid = next_id("S", cat.sources)
        folder = SOURCES / f"{sid}-{component(args.title)}"
        src = record("source", source_id=sid, title=args.title, kind=args.kind,
                     author=args.author, restrictions=args.restrictions)
    sid = src["source_id"]
    locator = args.locator or args.url or args.file
    require(locator, "需要指定获取位置 --locator")
    data = None
    if args.file:
        data = Path(args.file).read_bytes()
    elif args.stdin:
        data = sys.stdin.buffer.read()
    elif args.url:
        url = urlsplit(args.url)
        require(url.scheme in ("http", "https") and url.hostname and not url.username,
                "只支持不含凭据的 HTTP(S) 地址")
        with urlopen(args.url, timeout=25) as response:
            data = response.read()
    else:
        require(args.gap, "没有原文时请用 --gap 说明缺口")
    key = None
    reused = False
    if data is not None:
        require(data, "空文件无法用作快照，请说明缺口")
        checksum = sha(data)
        match = cat.db.execute(
            "SELECT snapshot_id FROM snapshots WHERE source_id=? AND sha256=? AND scope=?",
            (sid, checksum, args.scope)).fetchone()
        reused = bool(match)
        key = match[0] if match else next_id("P", [r[0] for r in cat.db.execute(
            "SELECT snapshot_id FROM snapshots WHERE source_id=?", (sid,))])
    gid = next_id("G", cat.inputs)
    g = record("acquisition", source_id=sid, acquisition_id=gid, acquired_at=now(),
               locator=locator, query=args.query, source_version=args.source_version,
               original_scope=args.original_scope or args.scope, gap=args.gap, snapshot_id=key)
    if not args.source:
        write(folder / "source.json", src)
    if key and not reused:
        snap = folder / "snapshots" / key
        raw = "original" + (Path(args.file).suffix if args.file else ".bin")
        component(raw)
        rec = record("snapshot", source_id=sid, snapshot_id=key, sha256=checksum,
                     scope=args.scope, path=raw)
        write(snap / raw, data)
        write(snap / "snapshot.json", rec)
    write(folder / "acquisitions" / f"{gid}.json", g)
    return dict(source_id=sid, acquisition_id=gid, snapshot_id=key,
                scope=args.scope, gap=args.gap, reused=reused, directory=str(folder))


def base_state(cat, aid):
    meta = read(cat.articles[aid] / "article.json", "article")
    seq = cat.latest[aid][0]["seq"] if aid in cat.latest else 0
    return dict(base_seq=seq, event_no=len(cat.events.get((aid, seq), [])),
                read_path=meta["read_path"])


def draft(cat, args):
    if args.action == "new":
        aid = next_id("A", cat.articles)
        topic, title = component(args.topic), component(args.title)
        folder = ARTICLES / f"{aid}-{title}"
        path = f"knowledge/{topic}/{title}/README.md"
        conflict(not files_in_reading(path) and not cat.db.execute(
            "SELECT 1 FROM articles WHERE read_path=?", (path,)).fetchone(), f"入口已占用 {path}")
        meta = record("article", article_id=aid, topic=topic, read_path=path, aliases=args.alias)
        write(folder / "article.json", meta)
        cat.articles[aid] = folder
    else:
        aid = args.article
        folder = lookup(cat.articles, aid)
    work = folder / "drafts/work"
    state = base_state(cat, aid)
    if (work / "base.json").exists():
        conflict(load(work / "base.json") == state, "已有草稿所依据的版本或失效范围已变化，请先保存并核对草稿")
    else:
        if state["base_seq"]:
            r, m = cat.latest[aid]
            decisions = m["decisions"]
            if any(e["kind"] != "partial" for e in cat.events.get((aid, r["seq"]), [])):
                body = history.historical(r["git_commit"], reading_dir(r["git_path"]))
                conflict(digest(m, body) == m["digest"], "历史正文校验失败")
            else:
                body = body_files(reading_dir(state["read_path"]), reading=True)
        else:
            title = Path(state["read_path"]).parent.name
            body, decisions = {"README.md": f"# {title}\n".encode()}, []
        for name, content in body.items():
            write(work / name, content)
        write(work / "decisions.json", decisions)
        write(work / "base.json", state)
    return dict(article_id=aid, path=str(work / "README.md"),
                decisions=str(work / "decisions.json"), **state)


def files_in_reading(path):
    target = reading_dir(path)
    return target.exists() and any(target.iterdir())


def gaps(cat, decisions):
    result = []
    for d in decisions:
        gid = d["acquisition_id"]
        lookup(cat.inputs, gid)
        gap = cat.db.execute("SELECT gap FROM acquisitions WHERE acquisition_id=?", (gid,)).fetchone()[0]
        if gap:
            result.append(f"{gid}: {gap}")
    return result


def prepare(cat, args):
    aid = args.article
    work = lookup(cat.articles, aid) / "drafts/work"
    require(work.is_dir(), "请先创建或编辑草稿")
    state = load(work / "base.json")
    conflict(state == base_state(cat, aid), "草稿所依据的版本或失效范围已变化")
    body = body_files(work)
    local = work / "decisions.json"
    source = Path(args.decisions) if args.decisions else local
    decisions = load(source)
    require(isinstance(decisions, list) and decisions, "请提供非空的取舍数组")
    title = body["README.md"].decode().splitlines()[0].removeprefix("# ").strip()
    mid = next_id("M", cat.manuscripts)
    m = record("manuscript", manuscript_id=mid, article_id=aid, base_seq=state["base_seq"],
               title=title, editor=args.editor, purpose=args.purpose, prepared_at=now(),
               decisions=decisions, digest="0" * 64)
    m["digest"] = digest(m, body)
    gaps(cat, decisions)
    if not source.samefile(local):
        previous = cat.latest[aid][1]["decisions"] if aid in cat.latest else []
        existing = load(local)
        conflict(existing in (previous, decisions),
                 f"{local} 已编辑，请先合并外部取舍文件，再直接使用草稿中的取舍")
        if existing != decisions:
            write(local, decisions, replace=True)
    candidate = work.parent / mid
    for name, content in body.items():
        write(candidate / name, content)
    write(candidate / "base.json", state)
    write(candidate / "manuscript.json", m)
    # Bind the editable copy to the last prepared candidate.
    write(work / "prepared.json", {"manuscript_id": mid,
          "work_decisions": sha((work / "decisions.json").read_bytes()),
          "inputs": input_hashes(cat, m)}, replace=True)
    cat.manuscripts[mid] = candidate
    return preview(cat, mid)


def input_hashes(cat, m):
    return {gid: [sha(p.read_bytes()) for p in lookup(cat.inputs, gid)]
            for gid in {d["acquisition_id"] for d in m["decisions"]}}


def preview(cat, mid):
    folder = lookup(cat.manuscripts, mid)
    m = read(folder / "manuscript.json", "manuscript")
    latest = cat.latest.get(m["article_id"])
    prior = reading_dir(base_state(cat, m["article_id"])["read_path"])
    old = body_files(prior) if latest and (prior / "README.md").exists() else {}
    new = body_files(folder)
    diff = difflib.unified_diff(old.get("README.md", b"").decode().splitlines(),
                                new["README.md"].decode().splitlines(), lineterm="")
    return dict(article_id=m["article_id"], manuscript_id=mid, digest=m["digest"],
                preview=str(folder / "README.md"), diff="\n".join(diff),
                assets_changed=sorted(k for k in new.keys() | old.keys()
                                      if k != "README.md" and old.get(k) != new.get(k)),
                gaps=gaps(cat, m["decisions"]), decisions=m["decisions"])


def current_candidate(cat, mid, expected):
    path = lookup(cat.manuscripts, mid)
    require(path.parent.name == "drafts", f"{mid} 已发布", "ALREADY_PUBLISHED", 3)
    m = read(path / "manuscript.json", "manuscript")
    work = path.parent / "work"
    prepared = load(work / "prepared.json")
    state = base_state(cat, m["article_id"])
    body = body_files(path)
    conflict(prepared["manuscript_id"] == mid and state == load(path / "base.json")
             and state == load(work / "base.json")
             and digest(m, body) == expected == m["digest"] == digest(m, body_files(work))
             and prepared["work_decisions"] == sha((work / "decisions.json").read_bytes())
             and load(work / "decisions.json") == m["decisions"]
             and prepared["inputs"] == input_hashes(cat, m),
             "稿件、草稿、依据或当前版本已变化，请重新准备候选稿并确认")
    return path, m, body


def confirm(cat, args):
    path, m, _ = current_candidate(cat, args.manuscript, args.digest)
    dest = path / "approval.json"
    item = record("approval", manuscript_id=args.manuscript, digest=m["digest"],
                  confirmed_by="owner", confirmed_at=now(),
                  evidence=Path(args.evidence_file).read_text(encoding="utf-8").strip())
    if dest.exists():
        conflict(read(dest, "approval")["evidence"] == item["evidence"], "该稿件已有不同的确认依据")
    else:
        write(dest, item)
    return dict(manuscript_id=args.manuscript, digest=args.digest, approval=str(dest))


def review(cat, args):
    path = lookup(cat.manuscripts, args.manuscript)
    require(path.parent.name == "drafts", "已发布的稿件请使用 trace")
    result = preview(cat, args.manuscript)
    if args.record:
        findings = Path(args.record).read_text(encoding="utf-8").strip()
        rid = next_id("R", [r[0] for r in cat.db.execute("SELECT review_id FROM reviews")])
        item = record("review", review_id=rid, manuscript_id=args.manuscript,
                      digest=result["digest"], reviewer=args.reviewer,
                      findings=findings, reviewed_at=now())
        write(path / "reviews" / f"{rid}.json", item)
        result["review_id"] = rid
    return result
