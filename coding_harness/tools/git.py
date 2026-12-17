"""Local git tools (subprocess). Feature-branch workflow only: committing on
a protected branch is refused here as defense-in-depth; the policy engine
additionally gates the explicit ``branch`` argument before dispatch.
"""

from __future__ import annotations

import subprocess

from .registry import ToolSpec

PROTECTED = ("main", "master")


def _git(rt, *argv: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *argv], cwd=str(rt.workdir),
                          capture_output=True, text=True, timeout=60, check=check)


def _fmt(proc: subprocess.CompletedProcess) -> str:
    out = (proc.stdout or "") + (proc.stderr or "")
    return f"$ git ...\n{out}\n(exit {proc.returncode})"


def _current_branch(rt) -> str:
    proc = _git(rt, "rev-parse", "--abbrev-ref", "HEAD")
    return (proc.stdout or "").strip()


def _status(args: dict, rt) -> str:
    return _fmt(_git(rt, "status", "--short", "--branch"))


def _branch(args: dict, rt) -> str:
    name = str(args.get("name") or "").strip()
    if not name:
        return _fmt(_git(rt, "branch", "--list"))
    if name in PROTECTED:
        return f"DENIED: {name!r} is a protected branch"
    proc = _git(rt, "checkout", "-b", name)
    if proc.returncode != 0:
        proc = _git(rt, "checkout", name)
    return _fmt(proc)


def _commit(args: dict, rt) -> str:
    branch = _current_branch(rt)
    if branch in PROTECTED:
        return (f"DENIED: current branch {branch!r} is protected. Create a "
                "feature branch first (git_branch), then commit.")
    message = str(args.get("message") or "agent candidate change").strip()
    _git(rt, "add", "-A")
    return _fmt(_git(rt, "commit", "-m", message))


def _diff(args: dict, rt) -> str:
    argv = ["diff"]
    if args.get("staged"):
        argv.append("--staged")
    return _fmt(_git(rt, *argv))


def _init(args: dict, rt) -> str:
    proc = _git(rt, "init", "-b", "main")
    return _fmt(proc)


def git_specs() -> list[ToolSpec]:
    return [
        ToolSpec("git_status", "Show working tree status.",
                 {"type": "object", "properties": {}}, _status, tags=("git",)),
        ToolSpec("git_branch",
                 "Create and switch to a feature branch (or list branches "
                 "when name is omitted). Protected branches are refused.",
                 {"type": "object", "properties": {"name": {"type": "string"}}},
                 _branch, tags=("git",)),
        ToolSpec("git_commit",
                 "Stage all changes and commit on the CURRENT feature branch.",
                 {"type": "object",
                  "properties": {"message": {"type": "string"},
                                 "branch": {"type": "string"}},
                  "required": ["message"]}, _commit, tags=("git",)),
        ToolSpec("git_diff", "Show uncommitted (or staged) diff.",
                 {"type": "object", "properties": {"staged": {"type": "boolean"}}},
                 _diff, tags=("git",)),
        ToolSpec("git_init", "Initialize a git repository in the workdir.",
                 {"type": "object", "properties": {}}, _init, tags=("git",)),
    ]