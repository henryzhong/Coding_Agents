"""Offline GitHub: local git repos + JSON stores, same interface as live.

Everything the live client does to GitHub happens here to a local sandbox:
branches/commits are real git operations, PRs and workflow runs are durable
JSON records. This lets the full candidate->policy->verify->PR flow run
end-to-end without network or credentials; flipping CODING_HARNESS_GITHUB_MODE
to ``live`` swaps in the real API with zero skill changes.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from .client import GitHubClient


def _slug(repo: str) -> str:
    return repo.replace("/", "__")


class OfflineGitHub(GitHubClient):
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.repos_dir = self.root / "repos"
        self.prs_dir = self.root / "prs"
        self.runs_dir = self.root / "runs"
        self.fixtures_dir = self.root / "fixtures"
        for d in (self.repos_dir, self.prs_dir, self.runs_dir, self.fixtures_dir):
            d.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ git
    def repo_path(self, repo: str) -> Path:
        return self.repos_dir / _slug(repo)

    def ensure_repo(self, repo: str, seed_files: dict[str, str] | None = None) -> Path:
        path = self.repo_path(repo)
        if not (path / ".git").exists():
            path.mkdir(parents=True, exist_ok=True)
            self._git(path, "init", "-b", "main")
            self._git(path, "config", "user.email", "harness@offline.local")
            self._git(path, "config", "user.name", "coding-harness")
            for name, content in (seed_files or {"README.md": f"# {repo}\n"}).items():
                target = path / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            self._git(path, "add", "-A")
            self._git(path, "commit", "-m", "seed")
        return path

    @staticmethod
    def _git(path: Path, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *argv], cwd=str(path),
                              capture_output=True, text=True, timeout=60)

    # -------------------------------------------------------------- alerts
    def list_dependabot_alerts(self, repo: str) -> list[dict]:
        fixture = self.fixtures_dir / _slug(repo) / "dependabot_alerts.json"
        if not fixture.exists():
            return []
        return json.loads(fixture.read_text(encoding="utf-8"))

    def put_alerts_fixture(self, repo: str, alerts: list[dict]) -> None:
        d = self.fixtures_dir / _slug(repo)
        d.mkdir(parents=True, exist_ok=True)
        (d / "dependabot_alerts.json").write_text(
            json.dumps(alerts, ensure_ascii=False, indent=2), encoding="utf-8")

    # ------------------------------------------------------------ branches
    def create_branch(self, repo: str, branch: str, base: str = "main") -> dict:
        path = self.ensure_repo(repo)
        proc = self._git(path, "checkout", "-b", branch, base)
        if proc.returncode != 0:
            proc = self._git(path, "checkout", branch)
        if proc.returncode != 0:
            raise RuntimeError(f"create_branch failed: {proc.stderr.strip()}")
        return {"repo": repo, "branch": branch, "base": base, "offline": True}

    def commit_files(self, repo: str, branch: str, files: dict[str, str],
                     message: str) -> dict:
        path = self.ensure_repo(repo)
        self._git(path, "checkout", branch)
        for name, content in files.items():
            target = path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        self._git(path, "add", "-A")
        proc = self._git(path, "commit", "-m", message)
        if proc.returncode != 0 and "nothing to commit" not in (proc.stdout + proc.stderr):
            raise RuntimeError(f"commit failed: {proc.stderr.strip()}")
        sha = self._git(path, "rev-parse", "HEAD").stdout.strip()
        return {"repo": repo, "branch": branch, "sha": sha,
                "files": sorted(files), "offline": True}

    # ----------------------------------------------------------------- PRs
    def create_pr(self, repo: str, title: str, body: str, head: str,
                  base: str = "main", checks: dict | None = None) -> dict:
        d = self.prs_dir / _slug(repo)
        d.mkdir(parents=True, exist_ok=True)
        number = len(list(d.glob("pr-*.json"))) + 1
        pr = {"number": number, "repo": repo, "title": title, "body": body,
              "head": head, "base": base, "state": "open",
              "url": f"offline://pr/{repo}/{number}",
              "checks": checks or {}, "created_at": time.time(),
              "mergeable_state": "human_review_required", "offline": True}
        (d / f"pr-{number}.json").write_text(
            json.dumps(pr, ensure_ascii=False, indent=2), encoding="utf-8")
        return pr

    def get_pr(self, repo: str, number: int) -> dict:
        path = self.prs_dir / _slug(repo) / f"pr-{number}.json"
        if not path.exists():
            raise KeyError(f"PR {repo}#{number} not found")
        return json.loads(path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------ workflows
    def trigger_workflow(self, repo: str, workflow: str, ref: str,
                         inputs: dict | None = None) -> dict:
        d = self.runs_dir / _slug(repo)
        d.mkdir(parents=True, exist_ok=True)
        run_id = len(list(d.glob("run-*.json"))) + 1
        run = {"id": run_id, "repo": repo, "workflow": workflow, "ref": ref,
               "inputs": inputs or {}, "status": "completed",
               "conclusion": "simulated_success",
               "note": "offline simulation; real container verification runs "
                       "in GitHub Actions when github_mode=live",
               "created_at": time.time()}
        (d / f"run-{run_id}.json").write_text(
            json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8")
        return run

    def list_workflow_runs(self, repo: str, branch: str | None = None) -> list[dict]:
        d = self.runs_dir / _slug(repo)
        runs = [json.loads(p.read_text(encoding="utf-8"))
                for p in sorted(d.glob("run-*.json"))]
        if branch:
            runs = [r for r in runs if r.get("ref") == branch]
        return runs