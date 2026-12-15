"""Run the public CLI against isolated repositories, never the personal wiki."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import tempfile
import unittest

KB = Path(__file__).resolve().parents[1] / "kb"


class WikiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Wiki test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        (self.root / "notes.md").write_text("手写原文")
        (self.root / "evidence.txt").write_text("模拟确认，测试会话第 1 条")
        self.source = self.kb("ingest", "--file", "notes.md", "--title", "实验",
                              "--scope", "全文", "--kind", "original")
        self.draft = self.kb("draft", "new", "--topic", "CUDA", "--title", "内存模型",
                             "--alias", "memory")
        self.text = self.root / self.draft["path"]
        self.text.write_text("# 内存模型\n\n有效部分\n\n过期待验\n")
        self.asset = self.text.parent / "assets/图.bin"
        self.asset.parent.mkdir()
        self.asset.write_bytes(b"\x00ABC")
        self.decisions = self.root / self.draft["decisions"]
        self.decisions.write_text(json.dumps([
            dict(action="keep", acquisition_id="G001", source_location="第 1 段",
                 target="第 1 段", reason="适用条件"),
            dict(action="omit", acquisition_id="G001", source_location="第 2 段",
                 reason="与主题无关")]))

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root)

    def kb(self, *args, code=0, data=None):
        result = subprocess.run([KB, *args, "--json"], input=data, cwd=self.root, capture_output=True)
        self.assertEqual(result.returncode, code, (args, result.stdout, result.stderr))
        output = json.loads(result.stdout)
        self.assertEqual(output["ok"], not code)
        return output["error" if code else "data"]

    def prepare(self):
        m = self.kb("prepare", "A001", "--purpose", "验证")
        return (m["manuscript_id"], "--digest", m["digest"])

    def approve(self):
        args = self.prepare()
        self.kb("confirm", *args, "--evidence-file", "evidence.txt")
        return args

    def test_publish_and_rebuild(self):
        (self.root / "other").write_text("不应提交")
        self.git("add", "other")
        args = self.approve()
        self.assertEqual(self.kb("search", "内存"), [])
        first = self.kb("publish", *args)
        self.assertEqual(first["version"], "v0.0.1")
        self.assertTrue(self.kb("publish", *args)["reused"])
        self.assertEqual(self.git("diff", "--cached", "--name-only").strip(), b"other")
        self.assertEqual(len(self.kb("search", "MEMORY")), 1)
        self.assertNotIn("version", self.kb("show", "A001"))
        self.assertEqual(len(self.kb("impact", "S001", "--snapshot", "P001")), 1)
        trace = self.kb("trace", "A001", "--version", "v0.0.1")
        self.assertEqual([r["action"] for r in trace], ["keep", "omit"])
        self.kb("draft", "edit", "A001")
        self.assertEqual(len(json.loads(self.decisions.read_text())), 2)
        self.text.write_text("# 内存模型\n\n新版\n")
        self.asset.write_bytes(b"new")
        next_args = self.approve()
        self.assertIn("有效部分", self.kb("show", "A001")["body"])
        self.kb("publish", *next_args)
        self.assertEqual(len(self.kb("history", "A001")), 2)
        self.assertIn("有效部分", self.git("show", first["git_commit"] + ":" + first["git_path"]).decode())
        self.assertEqual(self.git("show", first["git_commit"] + ":knowledge/CUDA/内存模型/assets/图.bin"), b"\x00ABC")
        (self.root / "_indexes/agentwiki.sqlite").unlink()
        self.kb("search", "新版", code=4)
        self.assertEqual(self.kb("reindex")["releases"], 2)
        self.assertIn("新版", self.kb("show", "A001")["body"])
        self.assertEqual(self.kb("check")["index"], "ok")

    def test_confirmation(self):
        args = self.prepare()
        self.kb("review", args[0], "--record", "evidence.txt")
        self.kb("publish", *args, code=3)
        self.kb("confirm", args[0], "--digest", "bad", "--evidence-file", "evidence.txt", code=3)
        self.kb("confirm", *args, "--evidence-file", "evidence.txt")
        for path in (self.text, self.asset, self.decisions):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(b"changed")
                self.kb("publish", *args, code=3)
                self.assertFalse((self.root / self.draft["read_path"]).exists())
                path.write_bytes(original)
        self.text.write_text("# 修改稿\n\n新内容")
        new = self.approve()
        self.kb("publish", *args, code=3)
        self.kb("publish", *new)
        self.assertEqual(len(self.kb("history", "A001")), 1)

    def test_ingest_scope(self):
        args = ("ingest", "--source", "S001", "--stdin", "--locator", "笔记", "--scope")
        again = self.kb(*args, "全文", data="手写原文".encode())
        self.assertTrue(again["reused"])
        self.assertNotEqual(again["acquisition_id"], self.source["acquisition_id"])
        self.assertFalse(self.kb(*args, "摘录", data="手写原文".encode())["reused"])
        self.assertFalse(self.kb(*args, "全文", data=b"new")["reused"])
        self.assertIsNone(self.kb("ingest", "--source", "S001", "--locator", "口述",
                                 "--scope", "未知", "--gap", "未保存")["snapshot_id"])
        self.kb("ingest", "--url", "file:///etc/passwd", "--source", "S001", "--scope", "全文", code=2)

    def test_http_snapshot_and_source_change(self):
        class Page(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<p>example</p>")

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Page) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/page"
                item = self.kb("ingest", "--url", url, "--scope", "全文", "--kind", "web",
                               "--title", "网页")
            finally:
                server.shutdown()
                worker.join()
        raw = self.root / item["directory"] / "snapshots/P001/original.bin"
        self.assertEqual(raw.read_bytes(), b"<p>example</p>")
        raw.write_bytes(b"changed")
        self.kb("check", code=3)
        self.kb("reindex", code=3)

    def test_retry_interrupted_checkout(self):
        args = self.approve()
        # Crash immediately after moving HEAD, before materializing any changed file.
        program = """
import os, sys
sys.path.insert(0, sys.argv.pop(1))
from agentwiki import history, cli
original = history.git
def simulate_crash(*args, **kwargs):
    output = original(*args, **kwargs)
    if args[0] == 'update-ref':
        os._exit(73)
    return output
history.git = simulate_crash
cli.main()
"""
        cmd = [sys.executable, "-c", program, str(KB.parent), "publish", *args]
        result = subprocess.run(cmd, cwd=self.root, capture_output=True)
        self.assertEqual(result.returncode, 73, result.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.kb("show", "A001", code=4)["code"], "PENDING")
        self.kb("publish", *args)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertIn("有效部分", self.kb("show", "A001")["body"])
        self.assertEqual(len(self.kb("history", "A001")), 1)
        self.assertEqual(self.kb("check")["index"], "ok")

    def test_external_decisions_and_recovery_from_git(self):
        decisions = self.decisions.read_bytes()
        self.decisions.write_text("[]")
        (self.root / "external.json").write_bytes(decisions)
        m = self.kb("prepare", "A001", "--purpose", "示例", "--decisions", "external.json")
        self.assertEqual(json.loads(self.decisions.read_text()), json.loads(decisions))
        args = (m["manuscript_id"], "--digest", m["digest"])
        self.kb("confirm", *args, "--evidence-file", "evidence.txt")
        self.kb("publish", *args)
        with tempfile.TemporaryDirectory() as dest:
            self.git("clone", "--quiet", "--no-local", str(self.root), dest)
            subprocess.run([KB, "reindex"], cwd=dest, capture_output=True, check=True)
            shown = subprocess.check_output([KB, "show", "A001"], cwd=dest)
            self.assertIn("有效部分", shown.decode())

    def test_conflict_on_staged_source_and_symlink(self):
        args = self.approve()
        self.git("add", self.source["directory"])
        self.kb("publish", *args, code=3)
        self.assertFalse((self.root / self.draft["read_path"]).exists())
        (self.text.parent / "assets/link").symlink_to(self.root / "notes.md")
        self.kb("publish", *args, code=2)

    def test_help_and_schema(self):
        result = subprocess.check_output([KB, "--schema"], cwd=self.root)
        self.assertEqual(len(json.loads(result)["commands"]), 14)
        schema = json.loads(subprocess.check_output([KB, "prepare", "--schema"], cwd=self.root))
        self.assertIn("digest", schema["returns"])
        self.kb("confirm", "M001", code=2)

    def test_event(self):
        self.kb("publish", *self.approve())
        entry = dict(kind="partial", affected="第 2 段", evidence="复核", reason="失效")
        (self.root / "event.json").write_text(json.dumps(entry))
        (self.root / "remove.txt").write_text("过期待验")
        args = ("event", "A001", "--version", "v0.0.1", "--record", "event.json")
        self.kb(*args, "--remove-text", "remove.txt", "--remove-asset", "assets/图.bin")
        self.assertEqual(self.kb("search", "过期待验"), [])
        self.assertIn("有效部分", self.kb("show", "A001")["body"])
        self.assertFalse((self.root / "knowledge/CUDA/内存模型/assets/图.bin").exists())
        (self.root / "event.json").write_text(json.dumps(dict(entry, kind="archive", affected="全部")))
        self.kb(*args)
        self.kb("reindex")
        self.assertIsNone(self.kb("show", "A001"))
        self.assertEqual(len(self.kb("history", "A001")), 1)
        self.kb("draft", "edit", "A001")
        self.assertIsNone(self.kb("show", "A001"))
        self.text.write_text("# 内存模型\n\n修订后的正文")
        self.kb("publish", *self.approve())
        self.assertIn("修订后的正文", self.kb("show", "A001")["body"])

    def test_changed_file_and_paths(self):
        self.kb("draft", "new", "--title", "test", "--topic", "..", code=2)
        self.kb("publish", *self.approve())
        path = self.root / self.draft["read_path"]
        path.write_text("手工修改")
        self.kb("show", "A001", code=4)
        self.kb("reindex", code=3)
        self.assertEqual(path.read_text(), "手工修改")


if __name__ == "__main__":
    unittest.main()
