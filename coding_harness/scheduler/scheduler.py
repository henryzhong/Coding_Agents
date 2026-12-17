"""Scheduler: executes the plan DAG with budgets, retries and resume.

Topological waves; tasks within a wave run sequentially by default
(max_parallel_tasks=1) or via a thread pool. A task is skipped on resume when
the state manager already records it ``done``. Failures stop the job unless
continue_on_error is set — a failed security gate must not cascade into
downstream publishes.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor

from ..planner.plan import Plan

log = logging.getLogger("coding_harness.scheduler")


class Scheduler:
    def __init__(self, settings, runner, state_manager):
        self.settings = settings
        self.runner = runner
        self.state = state_manager

    def _waves(self, plan: Plan) -> list[list]:
        done: set[str] = set()
        remaining = list(plan.tasks)
        waves = []
        while remaining:
            ready = [t for t in remaining if all(d in done for d in t.depends_on)]
            if not ready:
                raise ValueError("unresolvable dependencies (cycle)")
            waves.append(ready)
            done.update(t.id for t in ready)
            remaining = [t for t in remaining if t.id not in done]
        return waves

    def _run_task(self, task, project, run_dir) -> dict:
        attempts = max(1, task.retries + 1)
        outcome: dict = {}
        for attempt in range(1, attempts + 1):
            self.state.record_event("task_attempt", task_id=task.id, attempt=attempt)
            outcome = self.runner.run(task.to_dict(), project, run_dir, self.state)
            if outcome.get("result") == "done":
                break
            log.warning("task %s attempt %s failed: %s", task.id, attempt,
                        outcome.get("failure_class") or outcome.get("summary"))
        return outcome

    def execute(self, plan: Plan, project, run_dir) -> dict:
        started = time.time()
        prior = self.state.snapshot().get("tasks") or {}
        results: dict[str, dict] = {}
        failed: list[str] = []
        for wave in self._waves(plan):
            runnable = []
            for task in wave:
                if (prior.get(task.id) or {}).get("status") == "done":
                    self.state.record_event("task_skipped_resume", task_id=task.id)
                    results[task.id] = {"result": "done", "summary": "resumed: already done"}
                    continue
                runnable.append(task)
            if not runnable:
                continue
            if self.settings.max_parallel_tasks > 1 and len(runnable) > 1:
                with ThreadPoolExecutor(
                        max_workers=self.settings.max_parallel_tasks) as pool:
                    outcomes = list(pool.map(
                        lambda t: self._run_task(t, project, run_dir), runnable))
            else:
                outcomes = [self._run_task(t, project, run_dir) for t in runnable]
            for task, outcome in zip(runnable, outcomes):
                results[task.id] = outcome
                if outcome.get("result") != "done":
                    failed.append(task.id)
            if failed and not self.settings.continue_on_error:
                break
        status = "failed" if failed else "done"
        summary = {"status": status, "failed_tasks": failed,
                   "tasks": results, "duration_sec": round(time.time() - started, 2)}
        self.state.update({"status": status, "finished_at": time.time(),
                           "summary": summary})
        self.state.record_event("end", **{"status": status, "failed_tasks": failed})
        return summary