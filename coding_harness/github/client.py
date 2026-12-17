"""GitHub client contract.

The platform's change-governance flow is fixed:
    candidate changes -> policy checks -> CI verification -> PR -> HUMAN merge.
There is deliberately NO merge method on this interface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class GitHubClient(ABC):
    @abstractmethod
    def list_dependabot_alerts(self, repo: str) -> list[dict]: ...

    @abstractmethod
    def create_branch(self, repo: str, branch: str, base: str = "main") -> dict: ...

    @abstractmethod
    def commit_files(self, repo: str, branch: str, files: dict[str, str],
                     message: str) -> dict: ...

    @abstractmethod
    def create_pr(self, repo: str, title: str, body: str, head: str,
                  base: str = "main", checks: dict | None = None) -> dict: ...

    @abstractmethod
    def get_pr(self, repo: str, number: int) -> dict: ...

    @abstractmethod
    def trigger_workflow(self, repo: str, workflow: str, ref: str,
                         inputs: dict | None = None) -> dict: ...

    @abstractmethod
    def list_workflow_runs(self, repo: str, branch: str | None = None) -> list[dict]: ...