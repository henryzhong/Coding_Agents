"""FastAPI service layer over the platform facade.

Jobs run in background threads (the engine is sync by design); the API gives
status/events/resume plus memory and skill read endpoints and the policy
audit trail. No endpoint can merge a PR — that capability does not exist.
"""

from __future__ import annotations

import threading
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from ..config import Settings
from ..memory import build_memory
from ..platform import CodingHarness


class JobSpec(BaseModel):
    project: str = ""
    goal: str = ""
    skills: list[str] = []
    tasks: list[dict] = []
    job_id: str = ""


class DreamSpec(BaseModel):
    goal: str | None = None


def create_app(settings: Settings | None = None) -> FastAPI:
    harness = CodingHarness(settings)
    app = FastAPI(title="coding-harness", version="0.1.0")
    jobs_lock = threading.Lock()
    jobs: dict[str, dict] = {}

    def _run_bg(run_id: str, fn, *args):
        def target():
            try:
                result = fn(*args)
                with jobs_lock:
                    jobs[run_id] = {"state": "finished", "result": result}
            except Exception as exc:  # noqa: BLE001
                with jobs_lock:
                    jobs[run_id] = {"state": "error", "error": str(exc)}
        with jobs_lock:
            jobs[run_id] = {"state": "running"}
        threading.Thread(target=target, daemon=True).start()

    @app.get("/health")
    def health():
        return {"status": "ok", "config": harness.settings.describe()}

    @app.post("/jobs")
    def submit(spec: JobSpec):
        job = spec.model_dump()
        if not job.get("job_id"):
            job["job_id"] = f"run-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        if spec.project and spec.project not in harness.projects.names():
            raise HTTPException(404, f"unknown project {spec.project!r}")
        _run_bg(job["job_id"], harness.submit_job, job)
        return {"run_id": job["job_id"], "state": "running"}

    @app.get("/jobs")
    def list_jobs():
        return {"runs": harness.list_runs(), "in_flight": jobs}

    @app.get("/jobs/{run_id}")
    def job_status(run_id: str):
        snap = harness.job_status(run_id)
        if not snap:
            raise HTTPException(404, f"run {run_id} not found")
        return snap

    @app.get("/jobs/{run_id}/events")
    def job_events(run_id: str):
        return {"events": harness.job_events(run_id)}

    @app.post("/jobs/{run_id}/resume")
    def resume(run_id: str):
        if not harness.job_status(run_id):
            raise HTTPException(404, f"run {run_id} not found")
        _run_bg(run_id, harness.resume_job, run_id)
        return {"run_id": run_id, "state": "resuming"}

    @app.get("/skills")
    def skills():
        return {name: {"instructions": skill.instructions(),
                       "tools": [t.name for t in skill.tools()],
                       "templates": sorted(skill.template_whitelist())}
                for name, skill in harness.skills.items()}

    @app.get("/memory/search")
    def memory_search(q: str, k: int = 5):
        memory = build_memory(harness.settings, run_name="api")
        try:
            return {"query": q, "results": memory.search(q, k)}
        finally:
            memory.close()

    @app.post("/memory/dream")
    def memory_dream(spec: DreamSpec):
        memory = build_memory(harness.settings, run_name="api")
        try:
            return memory.dream(spec.goal)
        finally:
            memory.close()

    @app.get("/policy/audit")
    def policy_audit(run_id: str = ""):
        if run_id:
            events = harness.job_events(run_id)
        else:
            events = []
            for rid in harness.list_runs():
                events.extend(harness.job_events(rid))
        return {"decisions": [e for e in events
                              if e.get("type") == "policy_decision"]}

    # ------------------------------------------------------- L3 event trigger
    @app.post("/events/{event_name}")
    async def event_trigger(event_name: str, request: Request):
        """Declarative event -> skill routing (e.g. Dependabot webhook).

        URL for GitHub Dependabot alerts: POST /events/dependabot_alert
        (the vuln-fix manifest declares that event). If GITHUB_WEBHOOK_SECRET
        is set, X-Hub-Signature-256 HMAC is verified; unsigned requests are
        rejected. Without a secret the endpoint accepts unsigned payloads but
        records signed=false in the job's trigger audit field.
        """
        import hashlib
        import hmac
        import json as _json
        import os

        raw = await request.body()
        secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
        signed = False
        if secret:
            sig = request.headers.get("X-Hub-Signature-256", "")
            expected = "sha256=" + hmac.new(secret.encode(), raw,
                                            hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected):
                raise HTTPException(401, "invalid webhook signature")
            signed = True
        try:
            payload = _json.loads(raw or b"{}")
        except ValueError:
            raise HTTPException(400, "payload must be JSON")
        if not isinstance(payload, dict):
            raise HTTPException(400, "payload must be a JSON object")
        repo = str(payload.get("repo")
                   or (payload.get("repository") or {}).get("full_name") or "")
        project = payload.get("project") or harness.project_for_repo(repo)
        if not harness.skills_for_event(event_name):
            raise HTTPException(404, f"no skill declares event {event_name!r}")
        if not project:
            raise HTTPException(422, f"cannot resolve project for repo {repo!r}")
        run_id = f"evt-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        goal = str(payload.get("goal") or f"event trigger: {event_name}")

        def _trigger():
            return harness.trigger_event(event_name, project=project, repo=repo,
                                         goal=goal, payload=payload, signed=signed,
                                         job_id=run_id)
        _run_bg(run_id, _trigger)
        return {"run_id": run_id, "event": event_name, "project": project,
                "skills": harness.skills_for_event(event_name), "signed": signed}

    return app