"""Append-only per-step snapshots (ported from harness_next_mem DurableStepLog).

A half-written last line (process killed mid-write) is ignored on read, so
``latest()`` always returns the newest *complete* checkpoint.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Iterator

from ..engine.state import rehydrate, serializable


def safe_thread_id(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(name))[:180] or "default"


class DurableStepLog:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, thread_id: str) -> Path:
        return self.root / f"{safe_thread_id(thread_id)}.jsonl"

    def append(self, thread_id: str, node: str, state: dict) -> int:
        path = self.path(thread_id)
        # A crash can leave a half-written final line without a newline. Repair
        # it before appending, otherwise the next checkpoint would be glued to
        # that corrupt line and silently lost on read.
        if path.exists() and path.stat().st_size:
            with path.open("rb") as fh:
                fh.seek(-1, 2)
                tail = fh.read(1)
            if tail != b"\n":
                with path.open("ab") as fh:
                    fh.write(b"\n")
        with path.open("a", encoding="utf-8") as fh:
            record = {
                "seq": int(state.get("checkpoint_seq", 0)),
                "node": node,
                "at": round(time.time(), 3),
                "state": serializable(state),
            }
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            fh.flush()
        return record["seq"]

    def records(self, thread_id: str) -> list[dict]:
        path = self.path(thread_id)
        if not path.exists():
            return []
        out: list[dict] = []
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue                 # truncated tail after a crash
                if isinstance(rec, dict) and isinstance(rec.get("state"), dict):
                    out.append(rec)
        return out

    def latest(self, thread_id: str) -> dict | None:
        recs = self.records(thread_id)
        return recs[-1]["state"] if recs else None

    def history(self, thread_id: str) -> list[dict]:
        """Time-travel index: seq / node / timestamp for every checkpoint."""
        return [{"seq": r["seq"], "node": r["node"], "at": r.get("at")}
                for r in self.records(thread_id)]

    def replay(self, thread_id: str, upto_seq: int) -> dict | None:
        """State as of a given checkpoint (fork point for replay/debugging)."""
        for rec in self.records(thread_id):
            if int(rec.get("seq", -1)) == int(upto_seq):
                return rehydrate(rec["state"])
        return None

    def resume_state(self, thread_id: str, settings=None) -> dict | None:
        """Return a resumable state, or None when there is nothing to resume."""
        if settings is not None and not settings.resume_on_restart:
            return None
        raw = self.latest(thread_id)
        if not raw:
            return None
        state = rehydrate(raw)
        if state.get("terminal"):
            return None                     # already finished; start fresh
        return state

    def thread_ids(self) -> Iterator[str]:
        for p in sorted(self.root.glob("*.jsonl")):
            yield p.stem

    def clear(self, thread_id: str) -> None:
        try:
            self.path(thread_id).unlink()
        except FileNotFoundError:
            pass