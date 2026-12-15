"""Reconstruct the SQLite projection from portable records."""
import os
import sqlite3
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import history
from .core import (ARTICLES, DESIGN, INDEX, SOURCES, Error, body_files, canonical,
                   component, conflict, digest, files_in, read, reading_dir, require,
                   safe_path, sha, version)


def insert(db, item):
    fields = dict(item)
    kind = fields.pop("record")
    fields.pop("format_version")
    aliases = fields.pop("aliases", [])
    decisions = fields.pop("decisions", [])
    # Table and column names come only from schema-validated records.
    db.execute(f"INSERT INTO {kind}s ({','.join(fields)}) VALUES ({','.join('?' * len(fields))})",
               tuple(fields.values()))
    for alias in aliases:
        db.execute("INSERT INTO aliases VALUES (?,?)", (fields["article_id"], alias))
    for ordinal, d in enumerate(decisions, 1):
        db.execute("""INSERT INTO decisions VALUES
            (:manuscript_id,:ordinal,:acquisition_id,:source_location,
             :action,:target,:reason,:contributor)""",
                   {"target": None, "contributor": None, **d,
                    "manuscript_id": fields["manuscript_id"], "ordinal": ordinal})


def stamp(reader=False):
    """Detect changes even when an editor bypasses kb. No raw records read for search."""
    items = []
    roots = [Path("knowledge"), ARTICLES] if reader else [Path("knowledge"), ARTICLES, SOURCES]
    for root in roots:
        for current, dirs, names in os.walk(root):
            base = Path(current)
            for name in sorted(dirs):
                require(not (base / name).is_symlink(), f"目录不支持符号链接 {base / name}")
            if reader and base.parent == ARTICLES and "drafts" in dirs:
                dirs.remove("drafts")
            is_work = root == ARTICLES and base.parts[2:4] == ("drafts", "work")
            for name in names:
                path = base / name
                require(not path.is_symlink(), f"不支持符号链接 {path}")
                if not is_work:
                    st = path.stat()
                    items.append((str(path), st.st_size, st.st_ctime_ns, st.st_mtime_ns))
    return sha(canonical(sorted(items)))


def cached(reader):
    if not INDEX.exists():
        if not list(ARTICLES.glob("*/article.json")) and not list(SOURCES.glob("*/source.json")):
            return build().db
        raise Error("STALE_INDEX", "索引缺失，请运行 kb reindex", 4)
    db = sqlite3.connect(INDEX.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    key = "reader" if reader else "all"
    row = db.execute("SELECT value FROM cache_state WHERE name=?", (key,)).fetchone()
    require(row and row[0] == stamp(reader), "索引与文件不一致，请运行 kb reindex", "STALE_INDEX", 4)
    return db


class Catalog:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript((DESIGN / "index.sql").read_text(encoding="utf-8"))
        self.sources = {}
        self.articles = {}
        self.manuscripts = {}
        self.latest = {}
        self.events = {}
        self.inputs = {}

    def save(self):
        INDEX.parent.mkdir(exist_ok=True)
        self.db.commit()
        with NamedTemporaryFile(dir=INDEX.parent, delete=False) as tmp:
            path = Path(tmp.name)
        try:
            dest = sqlite3.connect(path)
            try:
                self.db.backup(dest)
            finally:
                dest.close()
            path.replace(INDEX)
        finally:
            path.unlink(missing_ok=True)

    def source(self, folder):
        meta = folder / "source.json"
        s = read(meta, "source")
        sid = s["source_id"]
        require(folder.name.startswith(sid + "-"), f"来源 ID 不匹配 {folder}")
        self.sources[sid] = folder
        insert(self.db, s)
        snaps = {}
        for directory in folder.glob("snapshots/*"):
            path = directory / "snapshot.json"
            rec = read(path, "snapshot")
            key = rec["snapshot_id"]
            require(rec["source_id"] == sid and key == path.parent.name, f"快照目录错误 {path}")
            raw = safe_path(str(path.parent / component(rec["path"])))
            conflict(sha(raw.read_bytes()) == rec["sha256"], f"原始文件校验不符 {raw}")
            snaps[key] = [path, raw]
            insert(self.db, rec)
        for path in folder.glob("acquisitions/*.json"):
            g = read(path, "acquisition")
            key = g["acquisition_id"]
            require(g["source_id"] == sid and path.stem == key, f"获取记录错误 {path}")
            insert(self.db, g)
            self.inputs[key] = [meta, path] + snaps.get(g.get("snapshot_id"), [])

    def manuscript(self, folder, aid, published):
        m = read(folder / "manuscript.json", "manuscript")
        mid = m["manuscript_id"]
        require(m["article_id"] == aid and (published or mid == folder.name),
                f"稿件归属错误 {folder}")
        self.manuscripts[mid] = folder
        if not published:
            conflict(m["digest"] == digest(m, body_files(folder)), f"候选稿已被修改 {folder}")
        insert(self.db, m)
        for p in folder.glob("reviews/*.json"):
            review = read(p, "review")
            require(review["manuscript_id"] == mid and p.stem == review["review_id"], f"审核记录错误 {p}")
            insert(self.db, review)
        approval = folder / "approval.json"
        if published or approval.exists():
            a = read(approval, "approval")
            conflict(a["manuscript_id"] == mid and a["digest"] == m["digest"], f"确认记录不匹配 {folder}")
            insert(self.db, a)
        return m

    def article(self, folder, deep):
        art = read(folder / "article.json", "article")
        aid = art["article_id"]
        require(folder.name.startswith(aid + "-"), f"文章 ID 不匹配 {folder}")
        self.articles[aid] = folder
        target = reading_dir(art["read_path"])
        insert(self.db, art)
        for draft in folder.glob("drafts/*/manuscript.json"):
            self.manuscript(draft.parent, aid, False)
        releases = []
        for path in folder.glob("releases/*"):
            require(path.is_dir(), f"无效发布目录 {path}")
            r = read(path / "release.json", "release")
            require(r["article_id"] == aid and path.name == version(r["seq"]), f"发布编号错误 {path}")
            releases.append((r["seq"], path, r))
        for seq, path, r in sorted(releases):
            m = self.manuscript(path, aid, True)
            conflict(r["manuscript_id"] == m["manuscript_id"], f"发布稿件不符 {path}")
            historical_dir = reading_dir(r["git_path"])
            if deep:
                files = history.historical(r["git_commit"], historical_dir)
                conflict(digest(m, files) == m["digest"], f"历史提交与稿件摘要不符 {path}")
            insert(self.db, r)
            self.latest[aid] = (r, m)
        events = []
        for path in folder.glob("events/*/*.json"):
            e = read(path, "event")
            require(e["article_id"] == aid and path.parent.name == version(e["seq"])
                    and path.stem == str(e["event_no"]), f"事件路径不符 {path}")
            events.append(e)
        for e in sorted(events, key=lambda e: (e["seq"], e["event_no"])):
            insert(self.db, e)
            self.events.setdefault((aid, e["seq"]), []).append(e)
        if not releases:
            conflict(not files_in(target), f"阅读入口已有未登记内容 {target}")
            return
        r, m = self.latest[aid]
        seq = r["seq"]
        events = self.events.get((aid, seq), [])
        if any(e["kind"] != "partial" for e in events):
            conflict(not files_in(target), f"已关闭入口仍有文件 {target}")
            return
        files = body_files(target, reading=True)
        expected = events[-1]["read_digest"] if events else m["digest"]
        conflict(digest(m, files) == expected, f"阅读区文件已变化 {target}")
        self.db.execute("INSERT INTO reading VALUES (?,?,?,?,?)",
                        (aid, seq, len(events), expected, files["README.md"].decode()))


def build(deep=False):
    start = stamp()
    cat = Catalog()
    for root, metadata in [(SOURCES, "source.json"), (ARTICLES, "article.json")]:
        for folder in sorted(root.glob("*")):
            if folder.is_dir():
                require((folder / metadata).is_file(), f"缺少 {folder / metadata}")
                if root == SOURCES:
                    cat.source(folder)
                else:
                    cat.article(folder, deep)
    known = {row[0] for row in cat.db.execute("SELECT read_path FROM articles")}
    for entry in Path("knowledge").glob("*/*/README.md"):
        conflict(str(entry) in known, f"存在未登记的阅读入口 {entry}")
    reader_stamp = stamp(True)
    conflict(start == stamp(), "重建期间文件被修改")
    cat.db.executemany("INSERT INTO cache_state VALUES (?,?)",
                      [("all", start), ("reader", reader_stamp)])
    cat.db.commit()
    return cat
