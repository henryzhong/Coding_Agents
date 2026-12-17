"""GitHub tools exposed to subagents (thin wrappers over the client).

There is intentionally no merge tool. PR creation is policy-gated (rate
limit, branch protection) before it reaches the client.
"""

from __future__ import annotations

import json

from .registry import ToolSpec


def _gh(rt):
    if rt.github is None:
        raise RuntimeError("no GitHub client bound to this run")
    return rt.github


def _repo(rt, args) -> str:
    return str(args.get("repo") or (rt.project.repo if rt.project else ""))


def _list_alerts(args: dict, rt) -> str:
    alerts = _gh(rt).list_dependabot_alerts(_repo(rt, args))
    return json.dumps(alerts, ensure_ascii=False)[:12000]


def _create_branch(args: dict, rt) -> str:
    out = _gh(rt).create_branch(_repo(rt, args), str(args.get("branch") or ""),
                                base=str(args.get("base") or "main"))
    return json.dumps(out, ensure_ascii=False, default=str)


def _commit_files(args: dict, rt) -> str:
    files = args.get("files") or {}
    if not isinstance(files, dict):
        return "ERROR: files must be a {path: content} object"
    out = _gh(rt).commit_files(_repo(rt, args), str(args.get("branch") or ""),
                               {str(k): str(v) for k, v in files.items()},
                               str(args.get("message") or "agent candidate change"))
    return json.dumps(out, ensure_ascii=False, default=str)


def _create_pr(args: dict, rt) -> str:
    repo = _repo(rt, args)
    pr = _gh(rt).create_pr(repo, str(args.get("title") or "agent candidate"),
                           str(args.get("body") or ""),
                           str(args.get("head") or ""),
                           base=str(args.get("base") or "main"))
    if rt.state is not None:
        rt.state.record_event("pr_created", repo=repo,
                              branch=args.get("head"), pr=pr.get("number"))
    return json.dumps(pr, ensure_ascii=False, default=str)


def _trigger_workflow(args: dict, rt) -> str:
    out = _gh(rt).trigger_workflow(_repo(rt, args), str(args.get("workflow") or ""),
                                   str(args.get("ref") or "main"),
                                   args.get("inputs") or {})
    return json.dumps(out, ensure_ascii=False, default=str)


def _list_runs(args: dict, rt) -> str:
    out = _gh(rt).list_workflow_runs(_repo(rt, args), args.get("branch"))
    return json.dumps(out, ensure_ascii=False, default=str)[:12000]


def github_specs() -> list[ToolSpec]:
    return [
        ToolSpec("github_list_alerts", "List open Dependabot alerts for the repo.",
                 {"type": "object", "properties": {"repo": {"type": "string"}}},
                 _list_alerts, tags=("github",)),
        ToolSpec("github_create_branch", "Create a feature branch from base.",
                 {"type": "object",
                  "properties": {"repo": {"type": "string"},
                                 "branch": {"type": "string"},
                                 "base": {"type": "string"}},
                  "required": ["branch"]}, _create_branch, tags=("github",)),
        ToolSpec("github_commit_files",
                 "Commit candidate files to a feature branch.",
                 {"type": "object",
                  "properties": {"repo": {"type": "string"},
                                 "branch": {"type": "string"},
                                 "files": {"type": "object"},
                                 "message": {"type": "string"}},
                  "required": ["branch", "files"]}, _commit_files, tags=("github",)),
        ToolSpec("github_create_pr",
                 "Open a PR for human review. Never merges.",
                 {"type": "object",
                  "properties": {"repo": {"type": "string"},
                                 "title": {"type": "string"},
                                 "body": {"type": "string"},
                                 "head": {"type": "string"},
                                 "base": {"type": "string"}},
                  "required": ["title", "head"]}, _create_pr, tags=("github",)),
        ToolSpec("github_trigger_workflow", "Dispatch a verification workflow.",
                 {"type": "object",
                  "properties": {"repo": {"type": "string"},
                                 "workflow": {"type": "string"},
                                 "ref": {"type": "string"},
                                 "inputs": {"type": "object"}},
                  "required": ["workflow", "ref"]}, _trigger_workflow, tags=("github",)),
        ToolSpec("github_list_runs", "List workflow runs (optionally by branch).",
                 {"type": "object",
                  "properties": {"repo": {"type": "string"},
                                 "branch": {"type": "string"}}},
                 _list_runs, tags=("github",)),
    ]