"""Trigger layer: L1 manifest expansion, L2 intent matching, L3 event routing."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coding_harness.api import create_app
from coding_harness.planner.planner import Planner, match_skills
from coding_harness.platform import CodingHarness
from coding_harness.skills import build_skill_registry

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def registry():
    return build_skill_registry()


@pytest.fixture
def harness(settings):
    return CodingHarness(settings)


# ------------------------------------------------------------------ L2 intent
def test_keyword_matching(registry):
    assert match_skills("修复 dependabot 漏洞清单", registry) == ["vuln-fix"]
    assert match_skills("生成 ANSIBLE 部署候选", registry) == ["ansible-cicd"]
    ranked = match_skills("ansible 部署又有漏洞", registry)
    assert set(ranked) == {"ansible-cicd", "vuln-fix"}
    assert match_skills("随便写点东西", registry) == []
    assert match_skills("", registry) == []


def test_auto_trigger_plan(settings, registry):
    planner = Planner(settings, skills=registry)
    plan = planner.plan({"job_id": "j", "project": "demo-api",
                         "goal": "消费 dependabot 漏洞并升级过期依赖"})
    assert plan.source == "auto-trigger"
    assert [t.skill for t in plan.tasks] == ["vuln-fix"]
    assert plan.tasks[0].role == "security_fixer"


def test_no_match_falls_back_to_coder(settings, registry):
    planner = Planner(settings, skills=registry)
    plan = planner.plan({"job_id": "j", "goal": "整理一下文档"})
    assert plan.tasks[0].role == "coder"


# ------------------------------------------------------- L1 manifest expansion
def test_task_template_comes_from_manifest(settings, registry):
    planner = Planner(settings, skills=registry)
    plan = planner.plan({"job_id": "j", "skills": ["ansible-cicd"]})
    task = plan.tasks[0]
    assert task.role == "iac_engineer"
    assert "deploy/site.yml" in task.deliverables
    assert "ansible-lint exit 0" in task.acceptance
    assert "skill_ansible_generate" in task.instruction


def test_skill_without_template_gets_generic_expansion(settings, tmp_path):
    pack = tmp_path / "skills" / "bare"
    pack.mkdir(parents=True)
    (pack / "skill.yaml").write_text(
        "name: bare\ninstructions: do it\nsteps: []\n", encoding="utf-8")
    registry = build_skill_registry(tmp_path / "skills")
    planner = Planner(settings, skills=registry)
    plan = planner.plan({"job_id": "j", "skills": ["bare"]})
    assert plan.tasks[0].role == "coder"
    assert "bare" in plan.tasks[0].instruction


def test_llm_catalog_includes_external_packs(settings, tmp_path):
    from coding_harness.planner.planner import _skill_catalog
    pack = tmp_path / "skills" / "hello"
    pack.mkdir(parents=True)
    (pack / "skill.yaml").write_text(
        "name: hello\ndescription: greet people\n"
        "triggers:\n  keywords: [hello]\nsteps: []\n", encoding="utf-8")
    registry = build_skill_registry(tmp_path / "skills")
    catalog = _skill_catalog(registry)
    assert "hello: greet people" in catalog
    assert "触发词: hello" in catalog


# ------------------------------------------------------------- L3 event routing
def test_event_routing(harness):
    assert harness.skills_for_event("dependabot_alert") == ["vuln-fix"]
    assert harness.skills_for_event("deploy_request") == ["ansible-cicd"]
    assert harness.skills_for_event("no_such_event") == []
    assert harness.project_for_repo("local/demo-api") == "demo-api"
    assert harness.project_for_repo("nobody/nothing") is None


def test_trigger_event_rejections(harness):
    with pytest.raises(ValueError, match="no skill declares"):
        harness.trigger_event("no_such_event", project="demo-api")
    with pytest.raises(ValueError, match="cannot resolve"):
        harness.trigger_event("dependabot_alert", repo="nobody/nothing")


def test_trigger_event_runs_job(harness):
    summary = harness.trigger_event("dependabot_alert", repo="local/demo-api")
    assert summary["status"] == "done", summary
    snap = harness.job_status(summary["run_id"])
    assert snap["job"]["trigger"]["event"] == "dependabot_alert"
    assert snap["plan"]["source"] == "deterministic"
    prs = list((harness.settings.github_root / "prs").rglob("pr-*.json"))
    assert prs


def test_auto_trigger_end_to_end(harness):
    summary = harness.submit_job({"project": "demo-api",
                                  "goal": "修复 dependabot 漏洞依赖"})
    assert summary["status"] == "done", summary
    snap = harness.job_status(summary["run_id"])
    assert snap["plan"]["source"] == "auto-trigger"
    assert "vuln-fix" in snap["tasks"]


# ------------------------------------------------------------------ API webhook
@pytest.fixture
def client(settings, tmp_path, monkeypatch):
    projects = tmp_path / "projects.yaml"
    projects.write_text(
        "projects:\n"
        "  demo-api:\n"
        "    repo: local/demo-api\n"
        "    tech_stack: [python, fastapi]\n"
        f"    source_dir: {ROOT / 'examples' / 'sample_project'}\n"
        "    vars:\n"
        "      app_name: demo-api\n"
        "      app_module: app\n"
        '      python_version: "3.12"\n'
        "      deploy_port: 8000\n"
        "      health_endpoint: /health\n"
        "    secrets: [postgres_password]\n",
        encoding="utf-8")
    import dataclasses
    settings = dataclasses.replace(settings, projects_file=str(projects))
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    with TestClient(create_app(settings)) as c:
        yield c


DEPENDABOT_PAYLOAD = {
    "action": "created",
    "repository": {"full_name": "local/demo-api"},
    "alert": {"number": 1, "dependency": {"package": {"name": "requests"}}},
}


def _wait_done(client, run_id, timeout=60):
    deadline = time.time() + timeout
    snap = {}
    while time.time() < deadline:
        snap = client.get(f"/jobs/{run_id}").json()
        if snap.get("status") in ("done", "failed"):
            return snap
        time.sleep(0.5)
    return snap


def test_event_endpoint_unsigned(client):
    resp = client.post("/events/dependabot_alert", json=DEPENDABOT_PAYLOAD)
    assert resp.status_code == 200
    body = resp.json()
    assert body["skills"] == ["vuln-fix"] and body["signed"] is False
    snap = _wait_done(client, body["run_id"])
    assert snap.get("status") == "done", snap
    assert snap["job"]["trigger"]["signed"] is False


def test_event_endpoint_unknown_event(client):
    assert client.post("/events/nope", json={}).status_code == 404


def test_event_endpoint_unresolved_project(client):
    resp = client.post("/events/dependabot_alert",
                       json={"repository": {"full_name": "nobody/nothing"}})
    assert resp.status_code == 422


def test_event_endpoint_signature(client, monkeypatch):
    secret = "whsec-test-123"
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", secret)
    body = json.dumps(DEPENDABOT_PAYLOAD).encode()
    good = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    resp = client.post("/events/dependabot_alert", content=body,
                       headers={"X-Hub-Signature-256": good,
                                "Content-Type": "application/json"})
    assert resp.status_code == 200 and resp.json()["signed"] is True
    bad = client.post("/events/dependabot_alert", content=body,
                      headers={"X-Hub-Signature-256": "sha256=deadbeef",
                               "Content-Type": "application/json"})
    assert bad.status_code == 401
    missing = client.post("/events/dependabot_alert", content=body,
                          headers={"Content-Type": "application/json"})
    assert missing.status_code == 401