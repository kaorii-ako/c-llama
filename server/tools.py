import fnmatch
import os
import re
from pathlib import Path

SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build", "target"}
MAX_LINES = 400
MAX_HITS = 100
MAX_FILES = 300
TOOL_CAP = 8000


class SandboxError(ValueError):
    pass


def resolve(root, path):
    root = Path(root).resolve()
    full = (root / str(path)).resolve()
    if not full.is_relative_to(root):
        raise SandboxError(f"path outside repo: {path}")
    return full


def matches(rel, pattern):
    if "/" not in pattern:
        return fnmatch.fnmatch(rel.rsplit("/", 1)[-1], pattern)
    return fnmatch.fnmatch(rel, pattern) or (pattern.startswith("**/") and fnmatch.fnmatch(rel, pattern[3:]))


def walk(root, pattern="*"):
    root = Path(root).resolve()
    if pattern.startswith("/") or ".." in Path(pattern).parts:
        raise SandboxError(f"pattern outside repo: {pattern}")
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP)
        for name in sorted(filenames):
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            if not matches(rel, pattern):
                continue
            try:
                resolve(root, rel)
            except SandboxError:
                continue
            yield rel, p


def read_file(root, path, start=1, end=None):
    f = resolve(root, path)
    if not f.is_file():
        return f"error: not a file: {path}"
    lines = f.read_text(errors="replace").splitlines()
    start = max(int(start or 1), 1)
    last = min(int(end) if end else len(lines), start + MAX_LINES - 1, len(lines))
    body = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, last + 1))
    return f"{body}\n[{path}: lines {start}-{last} of {len(lines)}]"


def list_dir(root, path="."):
    d = resolve(root, path)
    if not d.is_dir():
        return f"error: not a directory: {path}"
    return "\n".join(e.name + ("/" if e.is_dir() else "") for e in sorted(d.iterdir()) if e.name != ".git") or "(empty)"


def glob(root, pattern):
    out = [rel for rel, _ in walk(root, pattern)][: MAX_FILES + 1]
    if len(out) > MAX_FILES:
        out[-1] = f"[more than {MAX_FILES} files, narrow the pattern]"
    return "\n".join(out) or "no files"


def grep(root, pattern, glob="*"):
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return f"error: bad regex: {e}"
    hits = []
    for rel, p in walk(root, glob or "*"):
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        if "\0" in text[:1024]:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                hits.append(f"{rel}:{n}: {line.strip()[:200]}")
                if len(hits) >= MAX_HITS:
                    return "\n".join(hits) + f"\n[stopped at {MAX_HITS} hits, narrow the search]"
    return "\n".join(hits) or "no matches"


FUNCS = {"read_file": read_file, "list_dir": list_dir, "glob": glob, "grep": grep}


def run_tool(root, name, args):
    fn = FUNCS.get(name)
    if fn is None:
        return f"error: unknown tool {name}"
    try:
        out = fn(root, **args)
    except (SandboxError, OSError, TypeError, ValueError) as e:
        out = f"error: {e}"
    return out if len(out) <= TOOL_CAP else out[:TOOL_CAP] + "\n[output cut, narrow the request]"


def schema(name, description, props, required):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {"type": "object", "properties": props, "required": required}}}


TOOLS = [
    schema("read_file", "Read a file with line numbers. Use start/end to read a range (max 400 lines per call).",
           {"path": {"type": "string"}, "start": {"type": "integer"}, "end": {"type": "integer"}}, ["path"]),
    schema("grep", "Regex search file contents. Returns path:line: text. glob filters files, e.g. '*.py' or 'src/**/*.ts'.",
           {"pattern": {"type": "string"}, "glob": {"type": "string"}}, ["pattern"]),
    schema("glob", "List files matching a glob pattern, e.g. '**/*.py'.", {"pattern": {"type": "string"}}, ["pattern"]),
    schema("list_dir", "List a directory. Directories end with /.", {"path": {"type": "string"}}, []),
]
