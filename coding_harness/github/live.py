"""Live GitHub client (httpx, least-privilege token from GITHUB_TOKEN).

Security posture:
* the token is held in memory only, never logged or written to disk;
* no merge endpoint is implemented — merging stays a human action behind
  branch protection;
* 403/429 with rate-limit headers surface as explicit errors instead of
  silent retries that could hammer the API.
"""

from __future__ import annotations

import base64

import httpx

from .client import GitHubClient


class LiveGitHub(GitHubClient):
    def __init__(self, settings):
        if not settings.github_token:
            raise ValueError("github_mode=live requires GITHUB_TOKEN")
        self.api = settings.github_api_base
        self._headers = {
            "Authorization": f"Bearer {settings.github_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _request(self, method: str, path: str, **kwargs) -> dict | list:
        resp = httpx.request(method, f"{self.api}{path}",
                             headers=self._headers, timeout=30.0, **kwargs)
        if resp.status_code in (403, 429) and resp.headers.get("x-ratelimit-remaining") == "0":
            raise RuntimeError("GitHub API rate limit exhausted; retry after "
                               + resp.headers.get("x-ratelimit-reset", "unknown"))
        if resp.status_code >= 400:
            raise RuntimeError(f"GitHub API {method} {path} -> "
                               f"{resp.status_code}: {resp.text[:300]}")
        if resp.status_code == 204 or not resp.content:
            return {}
        return resp.json()

    def list_dependabot_alerts(self, repo: str) -> list[dict]:
        out: list[dict] = []
        page = 1
        while True:
            batch = self._request(
                "GET", f"/repos/{repo}/dependabot/alerts",
                params={"state": "open", "per_page": 100, "page": page})
            if not isinstance(batch, list) or not batch:
                break
            out.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return out

    def create_branch(self, repo: str, branch: str, base: str = "main") -> dict:
        ref = self._request("GET", f"/repos/{repo}/git/ref/heads/{base}")
        sha = ref["object"]["sha"]
        self._request("POST", f"/repos/{repo}/git/refs",
                      json={"ref": f"refs/heads/{branch}", "sha": sha})
        return {"repo": repo, "branch": branch, "base": base, "sha": sha}

    def commit_files(self, repo: str, branch: str, files: dict[str, str],
                     message: str) -> dict:
        # Contents API per file: simple and auditable; suited to the small
        # candidate diffs this platform produces (playbooks, workflows, pins).
        shas = {}
        for path, content in files.items():
            existing = None
            try:
                existing = self._request(
                    "GET", f"/repos/{repo}/contents/{path}",
                    params={"ref": branch})
            except RuntimeError:
                existing = None
            body = {"message": message, "branch": branch,
                    "content": base64.b64encode(content.encode()).decode()}
            if existing and existing.get("sha"):
                body["sha"] = existing["sha"]
            out = self._request("PUT", f"/repos/{repo}/contents/{path}", json=body)
            shas[path] = (out.get("content") or {}).get("sha", "")
        return {"repo": repo, "branch": branch, "files": shas}

    def create_pr(self, repo: str, title: str, body: str, head: str,
                  base: str = "main", checks: dict | None = None) -> dict:
        pr = self._request("POST", f"/repos/{repo}/pulls",
                           json={"title": title, "body": body,
                                 "head": head, "base": base})
        if checks:
            # Attach the local verification report as a PR comment so human
            # reviewers see exactly what was validated before the PR existed.
            import json
            self._request("POST", f"/repos/{repo}/issues/{pr['number']}/comments",
                          json={"body": "## Pre-PR verification report\n```json\n"
                                + json.dumps(checks, ensure_ascii=False, indent=2)
                                + "\n```"})
        return pr

    def get_pr(self, repo: str, number: int) -> dict:
        return self._request("GET", f"/repos/{repo}/pulls/{number}")

    def trigger_workflow(self, repo: str, workflow: str, ref: str,
                         inputs: dict | None = None) -> dict:
        self._request("POST",
                      f"/repos/{repo}/actions/workflows/{workflow}/dispatches",
                      json={"ref": ref, "inputs": inputs or {}})
        return {"repo": repo, "workflow": workflow, "ref": ref,
                "status": "dispatched"}

    def list_workflow_runs(self, repo: str, branch: str | None = None) -> list[dict]:
        params = {"per_page": 20}
        if branch:
            params["branch"] = branch
        out = self._request("GET", f"/repos/{repo}/actions/runs", params=params)
        return out.get("workflow_runs", []) if isinstance(out, dict) else []