"""Command dispatch and stable text/JSON responses."""
import argparse
import fcntl
from http.client import HTTPException
import json
import os
import sqlite3
import sys
from pathlib import Path

from . import history, release, workflow
from .core import ARTICLES, INDEX, SOURCES, Error, require, safe_path, sha
from .index import build, cached


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Error("INVALID_INPUT", message)


COMMANDS = {
    "ingest": (workflow.ingest, "记录一次获取，按内容与范围复用快照", "source_id acquisition_id snapshot_id scope reused gap directory"),
    "draft": (workflow.draft, "建立或继续编辑草稿", "article_id path decisions read_path base_seq event_no"),
    "prepare": (workflow.prepare, "固定候选稿，列出变动和缺口", "article_id manuscript_id digest preview diff assets_changed gaps decisions"),
    "review": (workflow.review, "查看稿件，指定 --record 时保存审核意见", "article_id manuscript_id digest preview diff assets_changed gaps decisions review_id"),
    "confirm": (workflow.confirm, "记录本人对指定稿件的对话确认依据", "manuscript_id digest approval"),
    "publish": (release.publish, "发布已确认的候选稿，创建本地 Git 历史", "article_id manuscript_id version seq git_commit git_path released_at reused"),
    "event": (release.event, "标记局部失效、整篇失效或归档", "article_id seq event_no kind affected reason evidence occurred_at"),
    "search": (None, "只搜索当前有效成品", "article_id topic title read_path"),
    "show": (None, "读取当前成品", "article_id topic title read_path body"),
    "history": (None, "列出文章的发布历史", "version manuscript_id released_at git_commit git_path"),
    "trace": (None, "核对指定版本的取舍和来源", "article_id manuscript_id version target action source_id snapshot_id acquisition_id locator source_location gap reason"),
    "impact": (None, "反查某个来源或快照被采用的位置", "article_id manuscript_id version target action source_id snapshot_id acquisition_id locator source_location gap reason"),
    "check": (None, "只读核对文件、历史和索引", "articles sources releases index"),
    "reindex": (None, "校验并重建 SQLite 索引", "articles sources releases index"),
}


def parser():
    root = Parser(prog="kb", description="AgentWiKi • 在知识库根目录运行。各命令支持 --json 和 --schema")
    root.add_argument("--root", default=".", help="知识库根目录")
    root.add_argument("--json", action="store_true")
    root.add_argument("--schema", action="store_true")
    group = root.add_subparsers(dest="command")
    commands = {}
    for name, (_, desc, _) in COMMANDS.items():
        commands[name] = group.add_parser(name, help=desc, description=desc)
    p = commands["ingest"]
    inputs = p.add_mutually_exclusive_group()
    inputs.add_argument("--file")
    inputs.add_argument("--url")
    inputs.add_argument("--stdin", action="store_true")
    p.add_argument("--scope", required=True, help="本次实际取得的范围")
    for opt in ("source", "title", "kind", "author", "restrictions", "original-scope",
                "locator", "gap", "query", "source-version"):
        p.add_argument("--" + opt)
    sub = commands["draft"].add_subparsers(dest="action", required=True)
    p = sub.add_parser("new", help="创建新文章")
    p.add_argument("--title", required=True)
    p.add_argument("--topic", required=True)
    p.add_argument("--alias", action="append", default=[])
    commands["draft new"] = p
    p = sub.add_parser("edit", help="继续编辑或从当前版本起草")
    p.add_argument("article")
    commands["draft edit"] = p
    p = commands["prepare"]
    p.add_argument("article")
    p.add_argument("--decisions", help="JSON 取舍数组，默认读取草稿内 decisions.json")
    p.add_argument("--purpose", required=True)
    p.add_argument("--editor", default="agent")
    for name in ("review", "confirm", "publish"):
        commands[name].add_argument("manuscript")
    commands["review"].add_argument("--record", help="文本形式的审核意见")
    commands["review"].add_argument("--reviewer", default="agent")
    for name in ("confirm", "publish"):
        commands[name].add_argument("--digest", required=True, help="prepare 返回的完整 SHA-256")
    commands["confirm"].add_argument("--evidence-file", required=True, help="确认原文和对话定位")
    for name in ("history", "trace", "show", "event"):
        commands[name].add_argument("article")
    for name in ("trace", "event"):
        commands[name].add_argument("--version", required=True)
    commands["event"].add_argument("--record", required=True, help="事件 JSON 文件")
    commands["event"].add_argument("--remove-text", help="局部失效时移除的段落文件")
    commands["event"].add_argument("--remove-asset", action="append", default=[])
    commands["search"].add_argument("text")
    commands["search"].add_argument("--topic")
    commands["impact"].add_argument("source")
    commands["impact"].add_argument("--snapshot")
    return root, commands


def schema(commands, argv):
    tokens = [x for x in argv if x != "--schema"]
    key = " ".join(tokens)
    if not key:
        return {"commands": {name: desc for name, (_, desc, _) in COMMANDS.items()}}
    require(key in commands, f"未知命令 {key}")
    command = tokens[0]
    p = commands[key]
    fields = [{"name": a.dest, "flags": a.option_strings, "required": a.required,
               "help": a.help, "choices": list(a.choices) if a.choices else None}
              for a in p._actions if a.dest != "help"]
    rules = {"ingest": ["--file/--stdin/--url 至多一种，未提供时必须说明 --gap",
                        "新来源需要 --kind 和 --title，缺少文件路径或网址时需 --locator"],
             "event": ["partial 需要 --remove-text"]}.get(command, [])
    return dict(command=key, usage=p.format_usage().strip(), arguments=fields, conditions=rules,
                returns=COMMANDS[command][2].split(), exits={0:"成功", 2:"输入", 3:"确认或冲突", 4:"索引、文件或 Git"})


def query(args):
    cmd = args.command
    db = cached(cmd in ("show", "search"))
    if cmd == "show":
        row = db.execute("SELECT * FROM current_articles WHERE article_id=?", (args.article,)).fetchone()
        return dict(row) if row else None
    if cmd == "search":
        db.create_function("matches", 1, lambda x: args.text.casefold() in x.casefold())
        rows = db.execute("""SELECT article_id,topic,title,read_path FROM current_articles c
              WHERE (? IS NULL OR topic=?) AND
              (matches(title) OR matches(topic) OR matches(body) OR EXISTS (
                SELECT 1 FROM aliases WHERE article_id=c.article_id AND matches(alias)))
              ORDER BY topic,title,article_id""", (args.topic, args.topic))
    elif cmd == "history":
        rows = db.execute("""SELECT version,manuscript_id,released_at,git_commit,git_path
                           FROM releases WHERE article_id=? ORDER BY seq""", (args.article,))
    elif cmd == "trace":
        rows = db.execute("SELECT * FROM trace WHERE article_id=? AND version=? ORDER BY ordinal",
                          (args.article, args.version))
    else:
        rows = db.execute("""SELECT * FROM trace WHERE source_id=? AND action<>'omit'
              AND (? IS NULL OR snapshot_id=?) ORDER BY article_id,seq,ordinal""",
                          (args.source, args.snapshot, args.snapshot))
    return [dict(r) for r in rows]


def run(args):
    cmd = args.command
    for folder in (ARTICLES, SOURCES, Path("knowledge"), INDEX.parent, INDEX):
        safe_path(str(folder))
    require(Path(".git").exists() or (ARTICLES.is_dir() and SOURCES.is_dir()),
            "请从知识库根目录运行，或使用 --root 指定目录")
    fn = COMMANDS[cmd][0]
    mutates = bool(fn) and (cmd != "review" or args.record)
    # Lock the directory itself, so read-only commands need not create a lock file.
    fd = os.open(".", os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if mutates or cmd == "reindex" else fcntl.LOCK_SH)
        if Path(".git").exists() and history.journal().exists():
            require(cmd in ("publish","event"), "有未完成的 Git 写入，请重试原发布或失效命令", "PENDING", 4)
        if not fn and cmd not in ("check", "reindex"):
            return query(args)
        if cmd in ("publish", "event"):
            history.check_git()
            args.operation = (f"publish {args.manuscript} {args.digest}" if cmd == "publish"
                              else f"event {args.article} {args.version} {sha(Path(args.record).read_bytes())}")
            if history.journal().exists():
                history.finish(args.operation)
        cat = build(deep=cmd in ("check", "reindex"))
        if fn:
            result = fn(cat, args)
            if mutates:
                build().save()
            return result
        if cmd == "reindex":
            cat.save()
        elif INDEX.exists():
            indexed = cached(False)
            for table, in cat.db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                sql = f"SELECT * FROM {table}"
                require(set(indexed.execute(sql).fetchall()) == set(cat.db.execute(sql).fetchall()),
                        f"索引表 {table} 内容不一致，请运行 kb reindex", "STALE_INDEX", 4)
        return dict(articles=len(cat.articles), sources=len(cat.sources),
                    releases=cat.db.execute("SELECT count(*) FROM releases").fetchone()[0],
                    index="ok" if INDEX.exists() else "missing")
    finally:
        os.close(fd)


def main():
    root, commands = parser()
    argv = sys.argv[1:]
    as_json = "--json" in argv or "--schema" in argv
    try:
        flags = [x for x in argv if x != "--json"]
        if "--schema" in flags:
            data = schema(commands, flags)
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return
        args = root.parse_args(flags)
        if not args.command:
            root.print_help()
            return
        os.chdir(args.root)
        data = run(args)
        if as_json:
            print(json.dumps(dict(ok=True, data=data, warnings=[]), ensure_ascii=False))
        elif args.command == "show":
            print(data["body"] if data else "库内暂无已确认的答案")
        elif args.command == "search":
            print("\n".join(f"{r['article_id']}  {r['title']}  {r['read_path']}" for r in data)
                  or "库内暂无已确认的答案")
        else:
            print(json.dumps(data, ensure_ascii=False, indent=2))
    except (Error, OSError, sqlite3.Error, ValueError, HTTPException) as exc:
        err = exc if isinstance(exc, Error) else Error("IO_ERROR", str(exc), 4)
        if as_json:
            print(json.dumps(dict(ok=False, error=dict(code=err.code, message=str(err))), ensure_ascii=False))
        else:
            print(f"{err.code}: {err}", file=sys.stderr)
        sys.exit(err.status)
