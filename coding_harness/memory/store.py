"""Four-layer file memory (L1 transcripts -> L2 notes -> L3 wiki -> L4 index).

Wraps the ported ``MemorySystem`` (fourlayer.py, verbatim from the validated
harness_next_mem implementation) with the episode-derivation rules proven in
A/B runs:

* failure episode  -> L2 observation note (low confidence, evidence-linked),
  unless the summary is infrastructure noise (429 / container faults are not
  task lessons);
* success episode  -> per-task success-path sketch (same task overwrites),
  so a second encounter can retrieve "how it worked", not only "it failed";
* every episode    -> adoption.jsonl line for offline dream correlation.

L1 is append-only and content-addressed; L4 is rebuilt by ``dream()`` and
capped at 200 lines / 25KB.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from .base import MemoryBackend
from .fourlayer import MemorySystem

INFRA_NOISE_RE = re.compile(
    r"(429|rate.?limit|container.*(unavailable|fault|error)|oci|"
    r"connection (refused|reset)|infra(structure)? (error|failure))",
    re.IGNORECASE)

_FAILURES = {"failed", "fail", "error", "timeout", "aborted", "stall",
             "guard_stop", "budget_exhausted", "step_cap", "acceptance_error",
             "environment_unavailable", "0", "false"}
_OK = {"done", "success", "passed", "complete", "completed", "1", "true"}


def _safe_slug(task_id: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", str(task_id or "")).strip("_")
    return s[:80] if s and not s.startswith("_") else ""


class FourLayerMemory(MemoryBackend):
    def __init__(self, store_dir: str | Path, run_name: str = "run"):
        self.store_dir = Path(store_dir)
        self.store_dir.mkdir(parents=True, exist_ok=True)
        self.ms = MemorySystem(self.store_dir)
        self._run_name = run_name

    def ensure(self) -> None:
        self.store_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ L1
    def record_episode(self, task_id: str, summary: str, outcome: str,
                       project: str = "") -> None:
        eid = self.ms.append_transcript(
            str(task_id) or self._run_name, "episode", str(summary)[:4000],
            {"kind": "episode", "outcome": str(outcome), "run": self._run_name,
             "project": project, "task": str(task_id), "ts": round(time.time(), 3)})
        self._adoption_line({"kind": "outcome", "run": self._run_name,
                             "task": str(task_id), "outcome": str(outcome),
                             "ts": round(time.time(), 3)})
        status = str(outcome).strip().lower()
        summary = str(summary)
        is_infra = bool(INFRA_NOISE_RE.search(summary))
        if status in _FAILURES:
            if is_infra:
                return          # infra noise stays in L1 only, no L2 pollution
            self.ms.write_note(
                note_id=f"live_{eid[:8]}",
                content=summary[:600],
                rule=f"失败复盘 {self._run_name}: {summary[:120]}",
                evidence="来自本次 run 的失败结果（现场记录，待 dreaming 校验）",
                source_transcript_ids=[eid],
                validation_status="observation",
                warning="现场失败笔记，置信度低；dreaming 会对照底账复核，"
                        "勿直接当硬性规则。",
                tags=["live", "failure", "observation"])
        elif status in _OK and not is_infra:
            slug = _safe_slug(task_id)
            if slug:
                self.ms.write_note(
                    note_id=f"sketch_{slug}",
                    content=summary[:1500],
                    rule=f"{slug}: {summary.splitlines()[0][:150]}",
                    evidence="来自本次 run 的成功结果（同题新成功自动覆盖本条）",
                    source_transcript_ids=[eid],
                    validation_status="rule",
                    warning="成功路径基于单次成功 run；对照当前任务判断适用性。",
                    tags=["task_sketch", "success"])

    def write_learning(self, rule: str, source_task: str) -> None:
        stable = hashlib.sha256(str(rule).encode("utf-8")).hexdigest()[:12]
        self.ms.write_note(
            note_id=f"learn_{stable}",
            content=str(rule), rule=str(rule)[:200],
            evidence=f"由 write_learning 写入，来源任务: {source_task}",
            source_transcript_ids=[], validation_status="observation",
            tags=["learning", "live"])

    # -------------------------------------------------------------- search
    def search(self, query: str, k: int = 5) -> list[str]:
        try:
            results = self.ms.search_scored(query, layer="all",
                                            top_k=max(0, k), mode="OR")
        except Exception:  # noqa: BLE001
            return []
        out = []
        for r in results:
            layer = r.get("layer")
            if layer == "transcript":
                out.append(f"[L1 transcript/{r.get('session_id')}] {r.get('content', '')}")
            elif layer == "note":
                out.append(f"[L2 note/{r.get('id')}] ({r.get('validation_status')}) "
                           f"{r.get('rule') or r.get('preview', '')}")
            elif layer == "wiki":
                out.append(f"[L3 wiki/{r.get('id')}] {r.get('preview', '')}")
        return out

    def recent_episodes(self, n: int = 5) -> list[str]:
        try:
            files = sorted(
                self.ms._list_files(self.ms.transcripts_dir, ".jsonl"),
                key=lambda p: p.stat().st_mtime, reverse=True)
        except Exception:  # noqa: BLE001
            return []
        out = []
        for f in files:
            if f.name.startswith("__scratch__"):
                continue
            try:
                episodes = []
                with open(f, encoding="utf-8") as fh:
                    for line in fh:
                        try:
                            ev = json.loads(line)
                        except (json.JSONDecodeError, ValueError):
                            continue
                        if isinstance(ev, dict) and ev.get("role") == "episode":
                            episodes.append(ev)
                if not episodes:
                    continue
                ev = episodes[-1]
                out.append(f"[{f.stem}] {str(ev.get('content', ''))[:200]}")
                if len(out) >= n:
                    break
            except Exception:  # noqa: BLE001
                continue
        return out

    def task_context(self, task_hint: str, k: int = 5) -> str:
        """Same/similar-task history from L1 (information-gap injection)."""
        try:
            words = [w for w in str(task_hint).lower()
                     .replace("-", " ").replace("_", " ").split()
                     if len(w) >= 2][:6]
            if not words:
                return ""
            results = self.ms.search_scored(" ".join(words), layer="transcripts",
                                            top_k=max(1, int(k)) * 3, mode="OR")
            out, seen = [], set()
            for r in results:
                sid = str(r.get("session_id") or "")
                if sid == self._run_name or sid in seen:
                    continue
                seen.add(sid)
                head = str(r.get("content") or "").split("\n")[0][:110]
                out.append(f"- [{sid[:40]}] {head}")
                if len(out) >= max(1, int(k)):
                    break
            return "\n".join(out)
        except Exception:  # noqa: BLE001
            return ""

    # ------------------------------------------------------------- L4 / dream
    def injected_context(self, max_bytes: int = 25 * 1024) -> str:
        try:
            return self.ms.get_injected_context(max_lines=200, max_bytes=max_bytes)
        except Exception:  # noqa: BLE001
            return ""

    def dream(self, goal: str | None = None) -> dict:
        try:
            return self.ms.dream(goal=goal)
        except Exception:  # noqa: BLE001
            return {"error": "dream failed"}

    def log_adoption(self, kind: str, payload: dict) -> None:
        self._adoption_line({"kind": kind, "run": self._run_name,
                             "ts": round(time.time(), 3), **payload})

    def _adoption_line(self, record: dict) -> None:
        try:
            with (self.store_dir / "adoption.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001
            pass