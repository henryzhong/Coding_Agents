"""Memory backend contract + failure isolation.

Ported from harness_next_mem/memory/base.py: a memory failure must NEVER
interrupt a run. ``GuardedBackend`` wraps every call, records the error for
post-run inspection and returns a safe default.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any

log = logging.getLogger("coding_harness.memory")


class MemoryBackend(ABC):
    @abstractmethod
    def record_episode(self, task_id: str, summary: str, outcome: str,
                       project: str = "") -> None: ...

    @abstractmethod
    def write_learning(self, rule: str, source_task: str) -> None: ...

    @abstractmethod
    def search(self, query: str, k: int = 5) -> list[str]: ...

    @abstractmethod
    def recent_episodes(self, n: int = 5) -> list[str]: ...

    def task_context(self, task_hint: str, k: int = 5) -> str:
        return ""

    def injected_context(self, max_bytes: int = 25 * 1024) -> str:
        return ""

    def dream(self, goal: str | None = None) -> dict:
        return {}

    def log_adoption(self, kind: str, payload: dict) -> None:
        pass

    def ensure(self) -> None:
        pass

    def close(self) -> None:
        pass


class GuardedBackend(MemoryBackend):
    def __init__(self, inner: MemoryBackend):
        self.inner = inner
        self.errors: list[tuple[str, str, str]] = []

    def _call(self, name: str, default: Any, *args, **kwargs) -> Any:
        try:
            return getattr(self.inner, name)(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self.errors.append((name, type(exc).__name__, str(exc)[:200]))
            log.warning("[memory] %s failed (%s): %s", name, type(exc).__name__, exc)
            return default

    def record_episode(self, task_id: str, summary: str, outcome: str,
                       project: str = "") -> None:
        self._call("record_episode", None, task_id, summary, outcome, project)

    def write_learning(self, rule: str, source_task: str) -> None:
        self._call("write_learning", None, rule, source_task)

    def search(self, query: str, k: int = 5) -> list[str]:
        return list(self._call("search", [], query, k) or [])

    def recent_episodes(self, n: int = 5) -> list[str]:
        return list(self._call("recent_episodes", [], n) or [])

    def task_context(self, task_hint: str, k: int = 5) -> str:
        return str(self._call("task_context", "", task_hint, k) or "")

    def injected_context(self, max_bytes: int = 25 * 1024) -> str:
        return str(self._call("injected_context", "", max_bytes) or "")

    def dream(self, goal: str | None = None) -> dict:
        return dict(self._call("dream", {}, goal) or {})

    def log_adoption(self, kind: str, payload: dict) -> None:
        self._call("log_adoption", None, kind, payload)

    def ensure(self) -> None:
        self._call("ensure", None)

    def close(self) -> None:
        self._call("close", None)