"""bash tool: subprocess in the task workdir with timeout + repeat guards."""

from __future__ import annotations

import subprocess

from .registry import ToolSpec

BASH_TIMEOUT_DEFAULT = 120


def _bash(args: dict, rt) -> str:
    command = str(args.get("command") or args.get("cmd") or "").strip()
    if not command:
        return "ERROR: empty command"
    if rt.repeat_guard(command):
        return ("DENIED: the same command was attempted 3 times consecutively. "
                "Change approach instead of repeating.")
    timeout = min(int(args.get("timeout") or BASH_TIMEOUT_DEFAULT), 600)
    try:
        proc = subprocess.run(
            ["bash", "-lc", command],
            cwd=str(rt.workdir), capture_output=True, text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"$ {command}\n(timeout after {timeout}s)\n(exit 124)"
    out = (proc.stdout or "") + (proc.stderr or "")
    return f"$ {command}\n{out}\n(exit {proc.returncode})"


def bash_spec() -> ToolSpec:
    return ToolSpec(
        "bash",
        "Run a shell command in the task workdir. Returns stdout+stderr and "
        "the exit code. Destructive commands are denied by policy.",
        {"type": "object",
         "properties": {
             "command": {"type": "string", "description": "The shell command"},
             "timeout": {"type": "integer", "description": "Seconds, max 600"},
         },
         "required": ["command"]},
        _bash, tags=("shell",))