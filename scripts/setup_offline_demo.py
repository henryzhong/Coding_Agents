"""Seed the offline GitHub sandbox for the demo job.

    .venv/bin/python scripts/setup_offline_demo.py [--var var]

Creates var/github_offline/repos/local__demo-api (real git repo seeded from
examples/sample_project) and installs the Dependabot alerts fixture.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from coding_harness.config import Settings, load_env_file  # noqa: E402
from coding_harness.github.offline import OfflineGitHub  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--var", default="var")
    parser.add_argument("--env-file", default=None)
    args = parser.parse_args()
    if args.env_file:
        load_env_file(args.env_file)
    settings = Settings.from_env({**__import__("os").environ,
                                  "CODING_HARNESS_VAR": args.var})
    gh = OfflineGitHub(settings.github_root)
    src = ROOT / "examples" / "sample_project"
    seed = {p.relative_to(src).as_posix(): p.read_text(encoding="utf-8")
            for p in sorted(src.rglob("*")) if p.is_file()}
    path = gh.ensure_repo("local/demo-api", seed)
    alerts = json.loads((ROOT / "examples" / "fixtures" /
                         "dependabot_alerts.json").read_text(encoding="utf-8"))
    gh.put_alerts_fixture("local/demo-api", alerts)
    print(json.dumps({"repo_path": str(path), "alerts_seeded": len(alerts)},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())