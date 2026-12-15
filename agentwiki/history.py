"""Create scoped local commits without consuming an existing staging area."""
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .core import Error, conflict, load, require, safe_path, sha, write


def git(*args, data=None, env=None, optional=False):
    result = subprocess.run(["git", "--literal-pathspecs", *args], input=data,
                            capture_output=True, env=env)
    if result.returncode:
        if optional:
            return None
        raise Error("GIT_ERROR", result.stderr.decode(errors="replace").strip(), 4)
    return result.stdout


def head():
    result = git("rev-parse", "--verify", "HEAD", optional=True)
    return result.strip().decode() if result else None


def historical(commit, folder):
    names = git("ls-tree", "-rz", "--name-only", commit, "--", str(folder))
    return {str(Path(p.decode()).relative_to(folder)): git("cat-file", "blob", f"{commit}:{p.decode()}")
            for p in names.split(b"\0") if p}


def commit(parent, changes, message):
    """Build an unreferenced commit from explicit bytes using a private index."""
    with TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git("read-tree", parent or "--empty", env=env)
        for path, content in changes.items():
            if content is None:
                git("update-index", "--force-remove", "--", str(path), env=env)
            else:
                blob = git("hash-object", "-w", "--stdin", data=content).decode().strip()
                git("update-index", "--add", "--cacheinfo", "100644", blob, str(path), env=env)
        tree = git("write-tree", env=env).decode().strip()
        parents = ["-p", parent] if parent else []
        return git("commit-tree", tree, *parents, "-m", message, env=env).decode().strip()


def check_git():
    root = git("rev-parse", "--show-toplevel").decode().strip()
    require(Path(root).resolve() == Path.cwd(), "请在本知识库根目录初始化 Git", "GIT_ERROR", 4)
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "rebase-merge", "rebase-apply"):
        path = Path(git("rev-parse", "--git-path", marker).decode().strip())
        conflict(not path.exists(), f"Git 操作尚未完成 {marker}")


def journal():
    return Path(git("rev-parse", "--absolute-git-dir").decode().strip()) / "agentwiki-pending.json"


def fingerprint(path):
    return sha(path.read_bytes()) if path.exists() else None


def staged(paths):
    return sha(git("ls-files", "--stage", "-z", "--", *paths))


def install(parent, new, before, changes, operation):
    """Update the branch only when both commits exist. A retry can finish the checkout."""
    check_git()
    conflict(head() == parent, "Git HEAD 已变化")
    paths = [str(p) for p in before]
    original_index = staged(paths)
    conflict(not git("diff", "--cached", "--name-only", "-z", "--", *paths),
             "目标文件已有暂存修改")
    for path, expected in before.items():
        conflict(fingerprint(path) == expected, f"写入前文件已变化 {path}")
    after = {str(p): sha(b) if b is not None else None for p, b in changes.items()}
    write(journal(), dict(parent=parent, new=new, before={str(k): v for k, v in before.items()},
                          after=after, operation=operation, index=original_index))
    finish(operation)


def finish(operation):
    """Resume only our own operation and never overwrite a third version."""
    check_git()
    log = journal()
    state = load(log)
    conflict(state["operation"] == operation, "上次发布或失效处理未完成，请重试原命令")
    old, new = state["parent"], state["new"]
    current = head()
    conflict(current in (old, new), "待恢复操作与 Git HEAD 不符")
    paths = list(state["before"])
    if staged(paths) != state["index"]:
        conflict(current == new and not git("diff", "--cached", "--name-only", "-z", "--", *paths),
                 "发布中途暂存区发生变化，请先核对")
    changed = {}
    for name, expected in state["before"].items():
        path = safe_path(name)
        require(path.parts[0] in {"knowledge", "_articles", "_sources"}, "非法写入路径")
        wanted = state["after"][name]
        content = git("cat-file", "blob", f"{new}:{name}") if wanted else None
        conflict(content is None or sha(content) == wanted, f"提交校验失败 {name}")
        actual = fingerprint(path)
        if actual != wanted:
            conflict(actual == expected, f"文件发生并发变化，保留现场 {path}")
            changed[path] = content
    if current != new:
        git("update-ref", "-m", "AgentWiKi " + operation, "HEAD", new, old or "0" * len(new))
    for path, content in changed.items():
        conflict(fingerprint(path) == state["before"][str(path)], f"文件已变化 {path}")
        if content is None:
            path.unlink()
        else:
            write(path, content, replace=path.exists())
    if staged(paths) == state["index"]:
        git("reset", "-q", new, "--", *paths)
    conflict(not git("diff", "--cached", "--name-only", "-z", "--", *paths),
             "发布中途暂存区发生变化，请先核对")
    log.unlink()
