"""LangGraph checkpointer (ported from harness_next_mem/graph/checkpointer.py).

``FileBackedSaver`` subclasses the upstream InMemorySaver and mirrors its
contents to disk. Two hard-won fixes are preserved verbatim:

1. ``_flush()`` must hold a lock AND use a per-write unique temp name:
   LangGraph calls ``put_writes`` from multiple worker threads; a shared
   ``.tmp`` name made two threads race on ``os.replace()`` and the loser
   raised FileNotFoundError, killing a healthy run.
2. Non-picklable attributes (locks) are skipped, not fatal.
"""

from __future__ import annotations

import logging
import os
import pickle
import threading
from pathlib import Path
from typing import Any

from .step_log import safe_thread_id

log = logging.getLogger("coding_harness.checkpoint")


def _memory_saver_class():
    try:
        from langgraph.checkpoint.memory import InMemorySaver  # langgraph>=0.6
        return InMemorySaver
    except ImportError:
        try:
            from langgraph.checkpoint.memory import MemorySaver  # older
            return MemorySaver
        except ImportError:
            return None


_MemSaver = _memory_saver_class()

if _MemSaver is not None:
    class FileBackedSaver(_MemSaver):  # type: ignore[misc, valid-type]
        def __init__(self, root: str | Path, thread_id: str = "default"):
            super().__init__()
            self._snapshot_path = Path(root) / f"{safe_thread_id(thread_id)}.langgraph.pkl"
            self._snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            self._flush_lock = threading.RLock()
            self._restore()

        def _restore(self) -> None:
            if not self._snapshot_path.exists():
                return
            try:
                snap = pickle.loads(self._snapshot_path.read_bytes())
                for key, value in snap.items():
                    if key == "_flush_lock":
                        continue
                    setattr(self, key, value)
                log.info("restored langgraph saver from %s", self._snapshot_path)
            except Exception as exc:  # noqa: BLE001
                log.warning("checkpoint restore failed (%s); starting clean", exc)

        def _flush(self) -> None:
            with self._flush_lock:
                snap: dict[str, Any] = {}
                for key, value in vars(self).items():
                    if key.startswith("_snapshot_path") or key == "_flush_lock":
                        continue
                    try:
                        pickle.dumps(value)
                    except Exception:  # noqa: BLE001 - locks etc. not picklable
                        continue
                    snap[key] = value
                tmp = self._snapshot_path.with_suffix(
                    f".{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_bytes(pickle.dumps(snap, protocol=pickle.HIGHEST_PROTOCOL))
                os.replace(tmp, self._snapshot_path)

        def put(self, *args, **kwargs):
            out = super().put(*args, **kwargs)
            self._flush()
            return out

        def put_writes(self, *args, **kwargs):
            out = super().put_writes(*args, **kwargs)
            self._flush()
            return out
else:  # pragma: no cover - exercised when langgraph is absent
    class FileBackedSaver:  # type: ignore[no-redef]
        def __init__(self, *_a, **_kw):
            raise RuntimeError("langgraph is not installed; cannot build a checkpointer")


def build_checkpointer(settings, *, thread_id: str = "default"):
    """Return a LangGraph checkpointer, or ``None`` when checkpoints are off."""
    backend = settings.checkpoint_backend
    if backend == "none":
        return None
    if _MemSaver is None:
        log.warning("langgraph missing; DurableStepLog only (file checkpoints)")
        return None
    root = Path(settings.checkpoint_dir)
    root.mkdir(parents=True, exist_ok=True)
    if backend == "memory":
        return _MemSaver()
    if backend == "file":
        return FileBackedSaver(root, thread_id)
    raise ValueError(f"unknown checkpoint backend {backend!r}")