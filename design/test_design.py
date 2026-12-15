"""Exercise the file-to-index mapping using synthetic records only."""

import hashlib
import json
import re
import sqlite3
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker, ValidationError

HERE = Path(__file__).parent
SCHEMA = json.loads((HERE / "records.schema.json").read_text(encoding="utf-8"))
VALIDATE = Draft202012Validator(SCHEMA, format_checker=FormatChecker()).validate
SQL = (HERE / "index.sql").read_text(encoding="utf-8")
TIME = "2026-12-15T09:00:00+08:00"
PATH = "knowledge/CUDA/测试/README.md"
DIGEST = "c" * 64


def record(record_type, **fields):
    return dict(format_version=1, record=record_type, **fields)


def manuscript_digest(manuscript, files):
    """Reference calculation for the format documented in README.md."""
    data = {
        "manuscript": {k: v for k, v in manuscript.items() if k != "digest"},
        "files": [[path, hashlib.sha256(files[path]).hexdigest()]
                  for path in sorted(files, key=str.encode)],
    }
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def load(db, item):
    """Test fixture importer. Input keys and record types must pass the schema."""
    VALIDATE(item)
    fields = dict(item)
    kind = fields.pop("record")
    fields.pop("format_version")
    aliases = fields.pop("aliases", [])
    decisions = fields.pop("decisions", [])
    table = kind + "s"
    columns = ", ".join(fields)
    params = ", ".join("?" for _ in fields)
    db.execute(f"INSERT INTO {table} ({columns}) VALUES ({params})", tuple(fields.values()))
    for alias in aliases:
        db.execute("INSERT INTO aliases VALUES (?, ?)", (fields["article_id"], alias))
    for index, decision in enumerate(decisions, 1):
        db.execute("""
            INSERT INTO decisions
            VALUES (:manuscript_id, :ordinal, :acquisition_id, :source_location,
                    :action, :target, :reason, :contributor)
        """, {"target": None, "contributor": None, **decision,
              "manuscript_id": fields["manuscript_id"], "ordinal": index})


def acquire(key="G1", **changes):
    fields = dict(
        acquisition_id=key, source_id="S1", acquired_at=TIME,
        locator="笔记本第 2 页", original_scope="全文", snapshot_id="P1"
    )
    return record("acquisition", **(fields | changes))


def submission(seq=1, article="A1"):
    key = f"M-{article}-{seq}"
    manuscript = record(
        "manuscript", manuscript_id=key, article_id=article, base_seq=seq - 1,
        title="测试", editor="agent", prepared_at=TIME, purpose="验证映射",
        digest=DIGEST, decisions=[
            dict(acquisition_id="G1", source_location="第 1 段",
                 action="keep", target="第 1 段", reason="保留条件"),
            dict(acquisition_id="G1", source_location="第 2 段",
                 action="omit", reason="与主题无关")])
    approval = record("approval", manuscript_id=key, digest=DIGEST,
                      confirmed_by="owner", confirmed_at=TIME, evidence="模拟确认")
    release = record("release", article_id=article, seq=seq, manuscript_id=key,
                     released_at=TIME, git_commit="a" * 40, git_path=PATH)
    return manuscript, approval, release


class IndexTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(SQL)
        self.snapshot = record("snapshot", source_id="S1", snapshot_id="P1",
                               sha256="b" * 64, scope="全文", path="original.md")
        self.article = record("article", article_id="A1", read_path=PATH,
                              topic="CUDA", aliases=["测试资料"])
        self.add(record("source", source_id="S1", kind="original", title="原稿"),
                 self.snapshot, acquire(), self.article)

    def add(self, *items):
        with self.db:
            for item in items:
                load(self.db, item)

    def rows(self, query):
        return self.db.execute(query).fetchall()

    def visible(self):
        return self.rows("SELECT body FROM current_articles")

    def test_schema(self):
        Draft202012Validator.check_schema(SCHEMA)
        record_without_snapshot = acquire()
        del record_without_snapshot["snapshot_id"]
        with self.assertRaises(ValidationError):
            VALIDATE(record_without_snapshot)
        VALIDATE(dict(record_without_snapshot, gap="仅有出处"))
        m, _, _ = submission()
        m["decisions"][1]["target"] = "误列为证据"
        with self.assertRaises(ValidationError):
            VALIDATE(m)

    def test_documented_examples(self):
        doc = (HERE / "README.md").read_text(encoding="utf-8")
        acquisition, manuscript = [
            json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", doc, re.S)
        ]
        self.add(record("source", source_id="S001", kind="original", title="实验笔记"),
                 dict(self.snapshot, source_id="S001", snapshot_id="P001"),
                 dict(self.article, article_id="A001", read_path="knowledge/CUDA/内存模型/README.md"),
                 acquisition, manuscript)
        query, = re.findall(r"```sql\n(.*?)\n```", doc, re.S)
        actual = self.db.execute(query, {"source": "S001", "snapshot": "P001"}).fetchall()
        self.assertEqual(actual, [("A001", "M001", None, "第 1 段", "适用范围第 1 段")])
        self.assertEqual(self.visible(), [])

    def test_stale_manuscript_and_repeated_publication(self):
        m, approval, release = submission()
        self.add(m, approval, release)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(release)
        newer, confirmed, next_release = submission(2)
        self.add(dict(newer, base_seq=0), confirmed)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(next_release)
        self.assertEqual(self.rows("SELECT version FROM releases"), [("v0.0.1",)])

    def test_snapshot_reuse_scope_and_source(self):
        self.add(acquire("G2", locator="另一条路径"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(dict(self.snapshot, snapshot_id="P2"))
        self.add(dict(self.snapshot, snapshot_id="P2", scope="摘要"))
        self.add(record("source", source_id="S2", kind="original", title="另一个来源"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(acquire("G3", source_id="S2"))
        self.assertEqual(self.rows("SELECT count(*) FROM acquisitions"), [(2,)])
        self.assertEqual(self.visible(), [])

    def test_review_and_changed_digest_cannot_publish(self):
        m, approval, release = submission()
        self.add(m, record("review", review_id="R1", manuscript_id=m["manuscript_id"],
                           digest=DIGEST, reviewed_at=TIME, reviewer="agent", findings="通过"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(release)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(dict(approval, digest="d" * 64))
        self.assertEqual(self.visible(), [])

    def test_confirmation_binds_body_assets_and_decisions(self):
        m, approval, release = submission()
        files = {"README.md": "原文".encode(), "assets/附件.txt": b"original"}
        digest = manuscript_digest(m, files)
        m["digest"] = approval["digest"] = digest
        self.assertEqual(manuscript_digest(m, dict(reversed(files.items()))), digest)
        for path in files:
            with self.subTest(path=path):
                changed = manuscript_digest(m, files | {path: b"edited"})
                self.assertNotEqual(changed, digest)
                with self.assertRaises(sqlite3.IntegrityError):
                    self.add(dict(m, digest=changed), approval, release)
        revised = dict(m, decisions=[dict(m["decisions"][0], reason="补充说明")])
        revised["digest"] = manuscript_digest(revised, files)
        self.assertNotEqual(revised["digest"], digest)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(revised, approval, release)
        for invalid in (dict(approval, confirmed_by="agent"), dict(approval, evidence=" ")):
            with self.assertRaises(ValidationError):
                VALIDATE(invalid)
        self.add(m, approval, release)
        self.assertEqual(self.rows("SELECT version FROM releases"), [("v0.0.1",)])

    def test_release_sequence_and_reverse_lookup(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(*submission(2))
        for seq in range(1, 101):
            self.add(*submission(seq))
        self.add(dict(self.article, article_id="A2", read_path="knowledge/CUDA/另一篇/README.md"))
        self.add(*submission(1, "A2"))
        self.assertEqual(self.rows("""
            SELECT version FROM releases WHERE article_id='A1' AND seq IN (9,10,99,100)
            ORDER BY seq
        """), [("v0.0.9",), ("v0.1.0",), ("v0.9.9",), ("v1.0.0",)])
        self.assertEqual(self.rows("""
            SELECT article_id, count(*) FROM trace
            WHERE source_id='S1' AND snapshot_id='P1' AND action <> 'omit'
            GROUP BY article_id ORDER BY article_id
        """), [("A1", 100), ("A2", 1)])
        self.assertEqual(self.rows("PRAGMA foreign_key_check"), [])

    def test_only_current_valid_text(self):
        self.add(*submission())
        self.db.execute("INSERT INTO reading VALUES ('A1',1,0,?,'首版')", (DIGEST,))
        m, approval, release = submission(2)
        self.add(m)
        self.assertEqual(self.visible(), [("首版",)])
        self.add(approval, release)
        self.assertEqual(self.visible(), [])
        self.db.execute("UPDATE reading SET seq=2, body='新版全文'")
        self.assertEqual(self.visible(), [("新版全文",)])
        event = record("event", article_id="A1", seq=2, event_no=1, kind="partial",
                       affected="第 1 段", reason="条件变化", evidence="复查", occurred_at=TIME)
        self.add(dict(event, read_digest="d" * 64))
        self.assertEqual(self.visible(), [])
        self.db.execute("UPDATE reading SET event_no=1")
        self.assertEqual(self.visible(), [])
        self.db.execute("UPDATE reading SET digest=?, body='仍有效部分'", ("d" * 64,))
        self.assertEqual(self.visible(), [("仍有效部分",)])
        self.add(dict(event, event_no=2, kind="archive", affected="全文"))
        self.db.execute("UPDATE reading SET event_no=2, digest=?", (DIGEST,))
        self.assertEqual(self.visible(), [])
        self.db.execute("UPDATE reading SET seq=1, event_no=0, body='首版'")
        self.assertEqual(self.visible(), [])


if __name__ == "__main__":
    unittest.main()
