"""Memory module: four file layers + graphiti temporal knowledge graph.

    L1 raw transcripts (append-only, content-addressed)   ─┐
    L2 memory notes (evidence + validation status)         │ FourLayerMemory
    L3 wiki (navigation / presentation)                    │
    L4 injected context (MEMORY.md, <=200 lines / 25KB)   ─┘
    graphiti: episodes -> entities/relations with temporal validity,
              hybrid semantic+BM25 search per project (group_id)

``Memory`` is the facade the rest of the platform talks to. Graphiti is an
enhancement layer: when it is disabled or fails, every method still works
through the four file layers.
"""

from __future__ import annotations

import logging

from .base import GuardedBackend, MemoryBackend
from .store import FourLayerMemory

log = logging.getLogger("coding_harness.memory")

__all__ = ["Memory", "MemoryBackend", "GuardedBackend", "FourLayerMemory",
           "build_memory"]


class Memory(MemoryBackend):
    def __init__(self, settings, run_name: str = "run"):
        self.settings = settings
        self.fourlayer = FourLayerMemory(settings.memory_dir, run_name=run_name)
        self.graphiti = None
        if settings.graphiti_enabled:
            try:
                from .graphiti_backend import GraphitiMemory
                self.graphiti = GraphitiMemory(settings)
            except Exception as exc:  # noqa: BLE001 - optional dependency
                log.warning("[memory] graphiti unavailable (%s); file layers only", exc)

    def record_episode(self, task_id: str, summary: str, outcome: str,
                       project: str = "") -> None:
        self.fourlayer.record_episode(task_id, summary, outcome, project)
        if self.graphiti is not None:
            self.graphiti.add_episode(
                name=f"{project or 'default'}/{task_id}",
                body=f"[{outcome}] {summary}",
                source_description=f"coding_harness run outcome (project={project or 'default'})",
                group_id=project or "default")

    def write_learning(self, rule: str, source_task: str) -> None:
        self.fourlayer.write_learning(rule, source_task)

    def search(self, query: str, k: int = 5) -> list[str]:
        out = self.fourlayer.search(query, k)
        if self.graphiti is not None and len(out) < k:
            facts = self.graphiti.search(query, k=k - len(out))
            out += [f"[graph fact] {f}" for f in facts]
        return out[:k]

    def recent_episodes(self, n: int = 5) -> list[str]:
        return self.fourlayer.recent_episodes(n)

    def task_context(self, task_hint: str, k: int = 5) -> str:
        parts = []
        base = self.fourlayer.task_context(task_hint, k)
        if base:
            parts.append(base)
        if self.graphiti is not None:
            facts = self.graphiti.search(task_hint, k=3)
            if facts:
                parts.append("graphiti 相关事实:\n" + "\n".join(f"- {f}" for f in facts))
        return "\n".join(parts)

    def injected_context(self, max_bytes: int = 25 * 1024) -> str:
        return self.fourlayer.injected_context(max_bytes)

    def dream(self, goal: str | None = None) -> dict:
        return self.fourlayer.dream(goal)

    def log_adoption(self, kind: str, payload: dict) -> None:
        self.fourlayer.log_adoption(kind, payload)

    def close(self) -> None:
        if self.graphiti is not None:
            self.graphiti.close()


def build_memory(settings, run_name: str = "run") -> GuardedBackend:
    backend = GuardedBackend(Memory(settings, run_name=run_name))
    backend.ensure()
    return backend