from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coding_harness.api import create_app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def client(settings, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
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
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


def test_health_no_secrets(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.text
    assert "api_key_configured" in body
    assert "ark-" not in body


def test_skills_listing(client):
    resp = client.get("/skills")
    assert resp.status_code == 200
    data = resp.json()
    assert "ansible-cicd" in data and "vuln-fix" in data
    assert "skill_ansible_generate" in data["ansible-cicd"]["tools"]


def test_submit_and_poll(client, tmp_path):
    # absolutize source_dir for the chdir'd sandbox
    resp = client.post("/jobs", json={"project": "demo-api",
                                      "skills": ["vuln-fix"],
                                      "job_id": "api-test-run"})
    assert resp.status_code == 200
    deadline = time.time() + 60
    status = None
    while time.time() < deadline:
        snap = client.get("/jobs/api-test-run").json()
        status = snap.get("status")
        if status in ("done", "failed"):
            break
        time.sleep(0.5)
    assert status == "done", snap
    events = client.get("/jobs/api-test-run/events").json()["events"]
    assert any(e["type"] == "pr_created" for e in events)
    audit = client.get("/policy/audit", params={"run_id": "api-test-run"}).json()
    assert audit["decisions"]


def test_memory_search_endpoint(client):
    resp = client.get("/memory/search", params={"q": "deploy"})
    assert resp.status_code == 200
    assert "results" in resp.json()