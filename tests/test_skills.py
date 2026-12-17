"""Skill-level tests against the offline GitHub sandbox (no network)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from coding_harness.github.offline import OfflineGitHub
from coding_harness.projects.registry import ProjectProfile
from coding_harness.skills import build_skill_registry
from coding_harness.state.manager import StateManager
from coding_harness.tools import build_default_runtime

REPO = "test/skill-repo"


def AnsibleCicdSkill():
    return build_skill_registry()["ansible-cicd"]


def VulnFixSkill():
    return build_skill_registry()["vuln-fix"]


@pytest.fixture
def skill_env(tmp_path, settings, sample_project_dir):
    workdir = tmp_path / "wd"
    shutil.copytree(sample_project_dir, workdir)
    gh = OfflineGitHub(tmp_path / "gh")
    seed = {p.relative_to(sample_project_dir).as_posix():
            p.read_text(encoding="utf-8")
            for p in sample_project_dir.rglob("*") if p.is_file()}
    gh.ensure_repo(REPO, seed)
    alerts = json.loads((Path(__file__).resolve().parent.parent / "examples" /
                         "fixtures" / "dependabot_alerts.json").read_text())
    gh.put_alerts_fixture(REPO, alerts)
    project = ProjectProfile(
        name="skill-repo", repo=REPO, tech_stack=["python", "fastapi"],
        vars={"app_name": "skill-repo", "app_module": "app",
              "python_version": "3.12", "deploy_port": 8000,
              "health_endpoint": "/health"},
        secrets=["postgres_password"])
    state = StateManager(tmp_path / "run")
    state.start_run("r", {})
    rt = build_default_runtime(settings, workdir, state)
    rt.project = project
    rt.github = gh
    return rt, gh, project


def test_ansible_generate_validate_publish(skill_env, monkeypatch, tmp_path):
    rt, gh, project = skill_env
    monkeypatch.delenv("ANSIBLE_VAULT_PASSWORD_FILE", raising=False)
    skill = AnsibleCicdSkill()
    for spec in skill.tools():
        rt.register(spec)

    out = json.loads(rt.dispatch("skill_ansible_generate", {}))
    assert "deploy/site.yml" in out["generated"]
    assert (rt.workdir / ".github/workflows/deploy-verify.yml").exists()

    out = json.loads(rt.dispatch("skill_ansible_validate", {}))
    assert out["passed"], out
    assert out["lint_exit"] == 0 and out["syntax_exit"] == 0

    out = json.loads(rt.dispatch("skill_ansible_publish", {}))
    assert out["published"], out
    pr = out["pr"]
    assert pr["state"] == "open"
    vault = (rt.workdir / "deploy/group_vars/vault.yml").read_text()
    assert vault.count("$ANSIBLE_VAULT;") == len(project.secrets)
    assert "!vault" in vault
    # PR exists in the sandbox with the verification report attached
    stored = gh.get_pr(REPO, pr["number"])
    assert stored["checks"]["passed"] is True
    assert stored["mergeable_state"] == "human_review_required"


def test_ansible_publish_blocked_without_validation(skill_env):
    rt, gh, project = skill_env
    skill = AnsibleCicdSkill()
    for spec in skill.tools():
        rt.register(spec)
    rt.dispatch("skill_ansible_generate", {})
    out = rt.dispatch("skill_ansible_publish", {})
    assert "ERROR" in out and "skill_ansible_validate" in out


def test_vuln_scan_fix_publish(skill_env):
    rt, gh, project = skill_env
    skill = VulnFixSkill()
    for spec in skill.tools():
        rt.register(spec)

    out = json.loads(rt.dispatch("skill_vuln_scan", {}))
    assert out["alerts"] == 2
    assert out["actions"]["requests"] == "upgrade"
    assert out["actions"]["uvicorn"] == "no-fix-available"

    out = json.loads(rt.dispatch("skill_vuln_fix", {}))
    assert out["passed"], out
    assert "requests" in out["applied"]
    reqs = (rt.workdir / "requirements.txt").read_text()
    assert "requests==2.31.0" in reqs
    assert "uvicorn==0.30.0" in reqs          # no-fix alert left untouched

    out = json.loads(rt.dispatch("skill_vuln_publish", {}))
    assert out["published"], out
    assert ".github/workflows/security-fix-verify.yml" in out["files"]
    pr = gh.get_pr(REPO, out["pr"]["number"])
    assert pr["checks"]["passed"] is True


def test_vuln_publish_failure_path(skill_env):
    rt, gh, project = skill_env
    skill = VulnFixSkill()
    for spec in skill.tools():
        rt.register(spec)
    rt.dispatch("skill_vuln_scan", {})
    # sabotage the regression tests so verification fails
    (rt.workdir / "tests" / "test_app.py").write_text("def test_bad():\n    assert False\n")
    out = json.loads(rt.dispatch("skill_vuln_fix", {}))
    assert out["passed"] is False
    out = json.loads(rt.dispatch("skill_vuln_publish", {}))
    assert out["published"] is False
    assert out["human_recommendations"]
    assert (rt.workdir / "security/failure-report.json").exists()
    assert not list((Path(gh.root) / "prs").rglob("pr-*.json"))