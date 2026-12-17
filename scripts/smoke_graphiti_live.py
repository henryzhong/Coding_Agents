"""One-shot LIVE smoke: graphiti entity extraction via the DeepSeek API.

    .venv/bin/python scripts/smoke_graphiti_live.py [--env-file .env]

Uses DEEPSEEK_API_KEY from the env file (never printed). Model: deepseek-flash
(= DeepSeek-V4.1-Flash-1214). Ingests one small episode about the demo project,
then searches the temporal graph. Requires network.

Note: DeepSeek has no embeddings endpoint; without an explicitly configured
third-party embedder the graph uses the deterministic offline embedder, so
search is lexical-grade. Extraction itself uses the real DeepSeek model.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from coding_harness.config import Settings, load_env_file  # noqa: E402
from coding_harness.memory.graphiti_backend import GraphitiMemory  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--var", default="var")
    args = parser.parse_args()
    load_env_file(args.env_file)
    os.environ["CODING_HARNESS_VAR"] = args.var
    os.environ["CODING_HARNESS_LLM"] = "deepseek"
    settings = Settings.from_env()
    if not settings.llm_api_key:
        print("DEEPSEEK_API_KEY not configured; skipping live smoke")
        return 2
    print(f"provider={settings.llm_impl} model={settings.primary_model} "
          f"base={settings.llm_base_url}")
    gm = GraphitiMemory(settings)
    ok = gm.add_episode(
        name="demo-api/deploy-lessons",
        body=("The demo-api project deploys with Ansible. The playbook must pass "
              "ansible-lint and a syntax check before publish. Secrets are encrypted "
              "with Ansible Vault; the vault password lives in GitHub Actions Secrets. "
              "The requests dependency was upgraded from 2.19.1 to 2.31.0 to fix "
              "CVE-2018-18074. Merging pull requests always requires human approval."),
        source_description="coding_harness live smoke episode",
        group_id="demo-api")
    print("add_episode:", ok)
    facts = gm.search("how are secrets handled in demo-api", k=5, group_id="demo-api")
    print("search facts:")
    for f in facts:
        print(" -", f)
    gm.close()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())