from __future__ import annotations

import time
from pathlib import Path

from coding_harness.controller.policy import PolicyContext, PolicyEngine


def ctx(tmp_path, **kw):
    return PolicyContext(workdir=Path(tmp_path), **kw)


def test_template_whitelist(tmp_path):
    pe = PolicyEngine()
    c = ctx(tmp_path, template_whitelist={"site.yml", "inventory.ini"})
    assert pe.check("ansible_generate", {"templates": ["site.yml"]}, c).allowed
    d = pe.check("ansible_generate", {"templates": ["evil.j2"]}, c)
    assert d.action == "deny" and d.rule == "template_whitelist"


def test_pr_rate_limit_window(tmp_path):
    pe = PolicyEngine()
    c = ctx(tmp_path, pr_rate_limit_per_hour=1)
    args = {"repo": "o/r", "head": "feat", "title": "t"}
    assert pe.check("github_create_pr", args, c).allowed
    c.pr_history.append({"repo": "o/r", "at": time.time() - 7200})  # 2h ago
    assert pe.check("github_create_pr", args, c).allowed
    c.pr_history.append({"repo": "o/r", "at": time.time()})
    assert pe.check("github_create_pr", args, c).rule == "pr_rate_limit"


def test_protected_branch_head(tmp_path):
    pe = PolicyEngine()
    c = ctx(tmp_path)
    d = pe.check("github_create_pr",
                 {"repo": "o/r", "head": "main", "title": "t"}, c)
    assert d.rule == "branch_protection"


def test_secret_scan_artifact(tmp_path):
    pe = PolicyEngine()
    assert pe.scan_artifact("normal content").allowed
    d = pe.scan_artifact("token=ghp_" + "a" * 36)
    assert d.action == "require_approval"
    assert pe.scan_artifact("$ANSIBLE_VAULT;1.1;AES256\nghp_" + "a" * 36).allowed


def test_write_relative_path_inside_workdir(tmp_path):
    pe = PolicyEngine()
    c = ctx(tmp_path)
    assert pe.check("write_file", {"path": "sub/x.txt", "content": "hi"}, c).allowed
    assert pe.check("write_file", {"path": "../escape.txt", "content": "hi"},
                    c).action == "deny"