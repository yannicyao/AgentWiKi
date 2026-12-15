"""File and record primitives. Paths are relative to the selected wiki root."""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from jsonschema import Draft202012Validator, FormatChecker

DESIGN = Path(__file__).resolve().parents[1] / "design"
ARTICLES = Path("_articles")
SOURCES = Path("_sources")
INDEX = Path("_indexes/agentwiki.sqlite")
SCHEMA = json.loads((DESIGN / "records.schema.json").read_text(encoding="utf-8"))
VALIDATORS = {
    name: Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/" + name},
                               format_checker=FormatChecker())
    for name in SCHEMA["$defs"] if name != "decision"
}


class Error(Exception):
    def __init__(self, code, message, status=2):
        super().__init__(message)
        self.code = code
        self.status = status


def require(condition, message, code="INVALID_INPUT", status=2):
    if not condition:
        raise Error(code, message, status)


def conflict(condition, message):
    require(condition, message, "CONTENT_CHANGED", 3)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise Error("INVALID_JSON", f"{path}: {exc}") from exc


def validate(obj, kind, where=""):
    error = next(VALIDATORS[kind].iter_errors(obj), None)
    if error:
        raise Error("INVALID_RECORD", f"{where or kind} {error.json_path}: {error.message}")
    return obj


def read(path, kind):
    return validate(load(path), kind, path)


def record(record_type, **fields):
    return validate(dict(format_version=1, record=record_type,
                         **{k: v for k, v in fields.items() if v is not None}), record_type)


def write(path, data, *, replace=False):
    """Publish an entire file at once, rejecting existing paths by default."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data if isinstance(data, bytes) else encoded(data))
            f.flush()
            if replace:
                os.replace(tmp, path)
            else:
                os.link(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def component(value):
    require(isinstance(value, str) and value.strip() and value == value.strip()
            and value.lower() not in {".", "..", ".git"} and "/" not in value
            and "\\" not in value and not any(ord(x) < 32 for x in value),
            f"无效文件名或目录名 {value!r}")
    return value


def safe_path(value):
    p = Path(value)
    require(not p.is_absolute() and p.parts and str(p) == value, f"无效路径 {value}")
    for piece in p.parts:
        component(piece)
    require(p.resolve() == Path.cwd() / p, f"禁止通过符号链接写入或读取 {value}")
    return p


def reading_dir(value):
    p = safe_path(value)
    require(len(p.parts) == 4 and p.parts[0] == "knowledge" and p.name == "README.md",
            f"无效阅读路径 {value}")
    return p.parent


def files_in(folder):
    if not folder.exists():
        return []
    result = []
    for path in sorted(folder.rglob("*")):
        require(not path.is_symlink(), f"资料目录中存在符号链接 {path}")
        if not path.is_dir():
            require(path.is_file(), f"非常规文件 {path}")
            result.append(path)
    return result


def body_files(folder, *, reading=False):
    files = {}
    for path in files_in(folder):
        name = path.relative_to(folder).as_posix()
        if name == "README.md" or name.startswith("assets/"):
            safe_path(str(path))
            files[name] = path.read_bytes()
        elif reading:
            raise Error("CONFLICT", f"阅读目录包含额外文件 {path}", 3)
    require(files.get("README.md", b"").decode().strip(), f"{folder}/README.md 为空或缺失")
    return files


def digest(m, files):
    value = {"manuscript": {k: v for k, v in m.items() if k != "digest"},
             "files": [[p, sha(files[p])] for p in sorted(files)]}
    return sha(canonical(value))


def next_id(prefix, ids):
    highest = max((int(i[1:]) for i in ids if i.startswith(prefix) and i[1:].isdigit()), default=0)
    return f"{prefix}{highest + 1:03d}"


def version(n):
    return f"v{n // 100}.{n // 10 % 10}.{n % 10}"
