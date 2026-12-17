"""Local filesystem tools, sandboxed to the task workdir."""

from __future__ import annotations

from pathlib import Path

from .registry import ToolSpec

READ_CAP = 200_000


def _resolve(rt, raw: str) -> Path:
    p = Path(str(raw))
    if not p.is_absolute():
        p = rt.workdir / p
    resolved = p.resolve()
    if not str(resolved).startswith(str(rt.workdir)):
        raise ValueError(f"path outside workdir: {raw}")
    return resolved


def _read_file(args: dict, rt) -> str:
    p = _resolve(rt, args.get("path") or "")
    if not p.exists():
        return f"ERROR: no such file: {p}"
    if p.is_dir():
        return f"ERROR: {p} is a directory (use list_dir)"
    data = p.read_text(encoding="utf-8", errors="replace")
    if len(data) > READ_CAP:
        data = data[:READ_CAP] + f"\n...[truncated, file is {p.stat().st_size} bytes]"
    return data


def _write_file(args: dict, rt) -> str:
    p = _resolve(rt, args.get("path") or "")
    content = str(args.get("content") or "")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"wrote {len(content.encode('utf-8'))} bytes to {p}"


def _list_dir(args: dict, rt) -> str:
    p = _resolve(rt, args.get("path") or ".")
    if not p.is_dir():
        return f"ERROR: not a directory: {p}"
    lines = []
    for entry in sorted(p.iterdir(), key=lambda e: e.name):
        kind = "d" if entry.is_dir() else "-"
        size = entry.stat().st_size if entry.is_file() else 0
        lines.append(f"{kind} {size:>10} {entry.name}")
    return "\n".join(lines) or "(empty)"


def read_file_spec() -> ToolSpec:
    return ToolSpec(
        "read_file", "Read a text file inside the workdir.",
        {"type": "object", "properties": {"path": {"type": "string"}},
         "required": ["path"]}, _read_file, tags=("fs",))


def write_file_spec() -> ToolSpec:
    return ToolSpec(
        "write_file",
        "Write a text file inside the workdir (creates parent dirs). "
        "Plaintext secrets are denied by policy; use vault tools.",
        {"type": "object",
         "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
         "required": ["path", "content"]}, _write_file, tags=("fs",))


def list_dir_spec() -> ToolSpec:
    return ToolSpec(
        "list_dir", "List a directory inside the workdir.",
        {"type": "object", "properties": {"path": {"type": "string"}}},
        _list_dir, tags=("fs",))