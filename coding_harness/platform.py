"""Platform facade: one object wires the whole pipeline for a job.

    submit_job: planner -> scheduler -> (per task) subagent -> context ->
                engine -> tools -> controller -> state -> checkpoint

Used by both the CLI and the FastAPI service so there is exactly one
implementation of the orchestration path.
"""

from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path

from .config import Settings
from .github import build_github
from .llm import build_llm
from .memory import build_memory
from .planner import Planner
from .planner.plan import Plan, PlanTask
from .projects import ProjectRegistry
from .scheduler import Scheduler
from .skills import build_skill_registry
from .state import StateManager
from .subagent import SubagentRunner, default_specs

log = logging.getLogger("coding_harness.platform")


class CodingHarness:
    def __init__(self, settings: Settings | None = None, skills_dir: str | None = None):
        self.settings = settings or Settings.from_env()
        for warning in self.settings.warnings():
            log.warning("[config] %s", warning)
        self.llm = build_llm(self.settings)
        self.github = build_github(self.settings)
        self.skills = build_skill_registry(skills_dir or self.settings.skills_dir or None)
        self.specs = default_specs()
        self.projects = ProjectRegistry.load(self.settings.projects_file)

    # ------------------------------------------------------------------ jobs
    def submit_job(self, job: dict) -> dict:
        run_id = str(job.get("job_id") or f"run-{time.strftime('%Y%m%d-%H%M%S')}-"
                     f"{uuid.uuid4().hex[:6]}")
        run_dir = self.settings.runs_dir / run_id
        state = StateManager(run_dir)
        state.start_run(run_id, job)
        project = None
        if job.get("project"):
            project = self.projects.get(str(job["project"]))
        if project is not None and hasattr(self.github, "ensure_repo"):
            seed = None
            if project.source_dir and Path(project.source_dir).is_dir():
                seed = {}
                src = Path(project.source_dir)
                for p in sorted(src.rglob("*")):
                    if p.is_file() and not any(
                            part in {".git", ".venv", "__pycache__"}
                            for part in p.relative_to(src).parts):
                        seed[p.relative_to(src).as_posix()] = p.read_text(
                            encoding="utf-8", errors="replace")
            self.github.ensure_repo(project.repo, seed)
        planner = Planner(self.settings, self.llm, skills=self.skills)
        plan = planner.plan({**job, "job_id": run_id}, project)
        state.update({"plan": plan.to_dict()})
        state.record_event("plan", source=plan.source,
                           tasks=[t.id for t in plan.tasks])
        memory = build_memory(self.settings, run_name=run_id)
        runner = SubagentRunner(self.settings, self.llm, self.github, memory,
                                self.skills, self.specs)
        scheduler = Scheduler(self.settings, runner, state)
        try:
            summary = scheduler.execute(plan, project, run_dir)
        finally:
            memory.close()
        summary["run_id"] = run_id
        summary["run_dir"] = str(run_dir)
        return summary

    def resume_job(self, run_id: str) -> dict:
        run_dir = self.settings.runs_dir / run_id
        state = StateManager(run_dir)
        snapshot = state.snapshot()
        if not snapshot.get("plan"):
            raise ValueError(f"run {run_id} has no stored plan; cannot resume")
        plan_raw = snapshot["plan"]
        plan = Plan(plan_raw["job_id"], plan_raw["project"], plan_raw.get("goal", ""),
                    [PlanTask.from_dict(t) for t in plan_raw["tasks"]],
                    source=plan_raw.get("source", "deterministic"))
        project = None
        if plan.project:
            project = self.projects.get(plan.project)
        state.update({"status": "running"})
        state.record_event("job_resume", run_id=run_id)
        memory = build_memory(self.settings, run_name=run_id)
        runner = SubagentRunner(self.settings, self.llm, self.github, memory,
                                self.skills, self.specs)
        scheduler = Scheduler(self.settings, runner, state)
        try:
            summary = scheduler.execute(plan, project, run_dir)
        finally:
            memory.close()
        summary["run_id"] = run_id
        summary["run_dir"] = str(run_dir)
        return summary

    # ------------------------------------------------------------- read APIs
    def skills_for_event(self, event: str) -> list[str]:
        """L3 routing: event name -> skills that declared it in triggers.events."""
        return [name for name, skill in sorted(self.skills.items())
                if event in (skill.triggers.get("events") or [])]

    def project_for_repo(self, repo: str) -> str | None:
        for name, profile in self.projects.profiles.items():
            if profile.repo == repo:
                return name
        return None

    def trigger_event(self, event: str, project: str | None = None,
                      repo: str | None = None, goal: str = "",
                      payload: dict | None = None, signed: bool = False,
                      job_id: str | None = None) -> dict:
        matched = self.skills_for_event(event)
        if not matched:
            raise ValueError(f"no skill declares event {event!r}")
        if not project and repo:
            project = self.project_for_repo(repo)
        if not project:
            raise ValueError(f"event {event!r}: cannot resolve a project "
                             f"(repo={repo!r}); pass project explicitly")
        job = {"project": project, "skills": matched,
               "goal": goal or f"event trigger: {event}",
               "trigger": {"event": event, "repo": repo or "", "signed": signed,
                           "payload_keys": sorted((payload or {}).keys())}}
        if job_id:
            job["job_id"] = job_id
        return self.submit_job(job)

    def job_status(self, run_id: str) -> dict:
        return StateManager(self.settings.runs_dir / run_id).snapshot()

    def job_events(self, run_id: str) -> list[dict]:
        return StateManager(self.settings.runs_dir / run_id).events()

    def list_runs(self) -> list[str]:
        root = self.settings.runs_dir
        if not root.exists():
            return []
        return sorted(p.name for p in root.iterdir() if p.is_dir())