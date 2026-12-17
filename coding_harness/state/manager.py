"""State manager: the single source of truth for a run.

Three durable channels under ``run_dir``:

* ``state.json``      – job / task status, budgets, outcome (atomic replace)
* ``events.jsonl``    – append-only event journal (start/step/tool_result/
                        policy_decision/final/end), the audit backbone
* ``artifacts.json``  – deliverable registry with sha256 provenance
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any


def _atomic_write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    os.replace(tmp, path)


class StateManager:
    def __init__(self, run_dir: str | Path):
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.run_dir / "state.json"
        self.events_path = self.run_dir / "events.jsonl"
        self.artifacts_path = self.run_dir / "artifacts.json"
        self._state: dict = self._read_json(self.state_path) or {}
        self._artifacts: list[dict] = self._read_json(self.artifacts_path) or []

    @staticmethod
    def _read_json(path: Path) -> Any:
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, ValueError):
            return None

    # ------------------------------------------------------------------ state
    def start_run(self, run_id: str, job: dict) -> None:
        self._state.update({
            "run_id": run_id,
            "job": job,
            "status": "running",
            "started_at": time.time(),
            "tasks": {},
        })
        self._flush()
        self.record_event("start", run_id=run_id, job=job)

    def update(self, patch: dict) -> None:
        self._state.update(patch)
        self._flush()

    def task_status(self, task_id: str, status: str, **fields) -> None:
        tasks = self._state.setdefault("tasks", {})
        entry = tasks.setdefault(task_id, {})
        entry.update({"status": status, "updated_at": time.time(), **fields})
        self._flush()
        self.record_event("task_status", task_id=task_id, status=status, **fields)

    def snapshot(self) -> dict:
        return dict(self._state)

    def _flush(self) -> None:
        _atomic_write_json(self.state_path, self._state)

    # ----------------------------------------------------------------- events
    def record_event(self, type_: str, **payload) -> None:
        record = {"t": round(time.time(), 3), "type": type_, **payload}
        with self.events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def events(self) -> list[dict]:
        if not self.events_path.exists():
            return []
        out = []
        with self.events_path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out

    # -------------------------------------------------------------- artifacts
    def register_artifact(self, path: str | Path, kind: str,
                          task_id: str = "") -> dict:
        p = Path(path)
        entry = {
            "path": str(p),
            "kind": kind,
            "task_id": task_id,
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else "",
            "bytes": p.stat().st_size if p.exists() else 0,
            "at": time.time(),
        }
        self._artifacts.append(entry)
        _atomic_write_json(self.artifacts_path, self._artifacts)
        self.record_event("artifact", **entry)
        return entry

    def artifacts(self) -> list[dict]:
        return list(self._artifacts)