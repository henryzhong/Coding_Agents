"""CLI entry point.

    coding-harness run examples/demo_job.yaml --offline
    coding-harness resume <run_id>
    coding-harness status <run_id> | events <run_id>
    coding-harness skills | memory search <q> | memory dream
    coding-harness serve --port 8000
    coding-harness selftest
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import yaml

from .config import Settings, load_env_file


def _settings(args) -> Settings:
    if getattr(args, "env_file", None):
        load_env_file(args.env_file)
    if getattr(args, "offline", False):
        os.environ["CODING_HARNESS_LLM"] = "fake"
        os.environ.setdefault("CODING_HARNESS_GITHUB_MODE", "offline")
    if getattr(args, "var", None):
        os.environ["CODING_HARNESS_VAR"] = args.var
    return Settings.from_env()


def _print(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="coding-harness")
    parser.add_argument("--env-file", help="load KEY=VALUE env file (no override)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="submit a job YAML through the full pipeline")
    p_run.add_argument("job_file")
    p_run.add_argument("--offline", action="store_true",
                       help="fake LLM + offline GitHub sandbox (no network)")
    p_run.add_argument("--var", help="var directory override")

    p_resume = sub.add_parser("resume", help="resume a run from checkpoints")
    p_resume.add_argument("run_id")
    p_resume.add_argument("--var")

    p_status = sub.add_parser("status")
    p_status.add_argument("run_id")
    p_status.add_argument("--var")

    p_events = sub.add_parser("events")
    p_events.add_argument("run_id")
    p_events.add_argument("--var")

    sub.add_parser("skills", help="list registered skills")

    p_trigger = sub.add_parser("trigger", help="L3 event trigger: route an event to skills")
    p_trigger.add_argument("event", help="event name declared in skill triggers.events")
    p_trigger.add_argument("--project", default=None)
    p_trigger.add_argument("--repo", default=None)
    p_trigger.add_argument("--goal", default="")
    p_trigger.add_argument("--payload", default=None, help="JSON payload file")
    p_trigger.add_argument("--offline", action="store_true")
    p_trigger.add_argument("--var")

    p_mem = sub.add_parser("memory")
    mem_sub = p_mem.add_subparsers(dest="mem_cmd", required=True)
    p_search = mem_sub.add_parser("search")
    p_search.add_argument("query")
    p_search.add_argument("-k", type=int, default=5)
    p_search.add_argument("--var")
    p_dream = mem_sub.add_parser("dream")
    p_dream.add_argument("--goal", default=None)
    p_dream.add_argument("--var")

    p_serve = sub.add_parser("serve", help="run the FastAPI service")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)

    sub.add_parser("selftest", help="zero-network self checks")

    args = parser.parse_args(argv)

    if args.cmd == "selftest":
        from .selftest import run_selftest
        return 0 if run_selftest() else 1

    settings = _settings(args)
    from .platform import CodingHarness

    if args.cmd == "run":
        job = yaml.safe_load(Path(args.job_file).read_text(encoding="utf-8")) or {}
        harness = CodingHarness(settings)
        _print(harness.submit_job(job))
        return 0
    if args.cmd == "resume":
        harness = CodingHarness(settings)
        _print(harness.resume_job(args.run_id))
        return 0
    if args.cmd == "status":
        harness = CodingHarness(settings)
        _print(harness.job_status(args.run_id))
        return 0
    if args.cmd == "events":
        harness = CodingHarness(settings)
        _print(harness.job_events(args.run_id))
        return 0
    if args.cmd == "skills":
        harness = CodingHarness(settings)
        _print({name: {"tools": [t.name for t in skill.tools()],
                       "templates": sorted(skill.template_whitelist()),
                       "triggers": skill.triggers}
                for name, skill in harness.skills.items()})
        return 0
    if args.cmd == "trigger":
        harness = CodingHarness(settings)
        payload = None
        if args.payload:
            payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
        _print(harness.trigger_event(args.event, project=args.project,
                                     repo=args.repo, goal=args.goal,
                                     payload=payload))
        return 0
    if args.cmd == "memory":
        from .memory import build_memory
        memory = build_memory(settings, run_name="cli")
        try:
            if args.mem_cmd == "search":
                _print(memory.search(args.query, args.k))
            else:
                _print(memory.dream(args.goal))
        finally:
            memory.close()
        return 0
    if args.cmd == "serve":
        import uvicorn
        from .api import create_app
        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())