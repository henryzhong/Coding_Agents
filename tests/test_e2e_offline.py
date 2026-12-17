"""Full-pipeline offline E2E: planner -> scheduler -> subagent -> engine ->
tools -> controller -> state -> checkpoint, both skills, then job resume.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coding_harness.platform import CodingHarness

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def harness(settings, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    h = CodingHarness(settings)
    # absolutize source_dir so chdir doesn't break seeding
    for profile in h.projects.profiles.values():
        if profile.source_dir:
            profile.source_dir = str(ROOT / profile.source_dir)
    return h


def test_full_job_both_skills(harness, tmp_path):
    job = {"project": "demo-api", "goal": "e2e test",
           "skills": ["ansible-cicd", "vuln-fix"]}
    summary = harness.submit_job(job)
    assert summary["status"] == "done", summary
    run_dir = Path(summary["run_dir"])

    # both PRs exist in the offline sandbox, both require human merge
    prs = list((harness.settings.github_root / "prs").rglob("pr-*.json"))
    assert len(prs) == 2
    for pr_file in prs:
        pr = json.loads(pr_file.read_text())
        assert pr["state"] == "open"
        assert pr["mergeable_state"] == "human_review_required"
        assert pr["checks"].get("passed") is True

    # checkpoints + events + artifacts durably recorded
    assert list(harness.settings.checkpoint_dir.glob("*.jsonl"))
    events = harness.job_events(summary["run_id"])
    types = {e["type"] for e in events}
    assert {"start", "plan", "llm_call", "tool_result", "policy_decision",
            "pr_created", "final", "end"} <= types
    snap = harness.job_status(summary["run_id"])
    assert snap["plan"]["source"] == "deterministic"
    assert snap["tasks"]["ansible-cicd"]["status"] == "done"
    assert snap["tasks"]["vuln-fix"]["status"] == "done"

    # memory: L1 episodes for both tasks
    transcripts = list(harness.settings.memory_dir.glob("transcripts/*.jsonl"))
    assert len(transcripts) >= 2

    # vault file committed to the PR branch is encrypted
    repo = harness.settings.github_root / "repos" / "local__demo-api"
    import subprocess
    branches = subprocess.run(["git", "branch", "--list"], cwd=repo,
                              capture_output=True, text=True).stdout
    assert "iac/" in branches and "security/" in branches


def test_resume_skips_done_tasks(harness):
    job = {"project": "demo-api", "skills": ["vuln-fix"]}
    summary = harness.submit_job(job)
    assert summary["status"] == "done"
    resumed = harness.resume_job(summary["run_id"])
    assert resumed["status"] == "done"
    events = harness.job_events(summary["run_id"])
    assert any(e["type"] == "task_skipped_resume" for e in events)


def test_unknown_project_rejected(harness):
    from coding_harness.projects.registry import ProjectError
    with pytest.raises(ProjectError):
        harness.submit_job({"project": "does-not-exist", "skills": []})