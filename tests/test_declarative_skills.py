"""Declarative skill system: manifest validation, pluggable loading, overrides."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from coding_harness.skills import build_skill_registry
from coding_harness.skills.declarative import SkillManifestError, load_pack


def test_builtin_packs_load_declaratively():
    registry = build_skill_registry()
    assert {"ansible-cicd", "vuln-fix"} <= set(registry)
    ansible = registry["ansible-cicd"]
    assert [t.name for t in ansible.tools()] == [
        "skill_ansible_generate", "skill_ansible_validate", "skill_ansible_publish"]
    assert ansible.template_whitelist() == {
        "site.yml", "inventory.ini", "group_vars/all.yml",
        "templates/app.service.j2", "docker-compose.yml"}
    vuln = registry["vuln-fix"]
    assert [t.name for t in vuln.tools()] == [
        "skill_vuln_scan", "skill_vuln_fix", "skill_vuln_publish"]
    assert "skill_ansible_generate" in ansible.instructions()


def _pack(tmp_path: Path, manifest: str, files: dict[str, str] | None = None) -> Path:
    pack = tmp_path / "my-pack"
    pack.mkdir(parents=True, exist_ok=True)
    (pack / "skill.yaml").write_text(textwrap.dedent(manifest), encoding="utf-8")
    for rel, content in (files or {}).items():
        target = pack / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return pack


GOOD = """\
    name: hello-pack
    instructions: say hello
    steps:
      - id: greet
        action: render_templates
        params:
          dest: out
          templates:
            hello.txt: templates/hello.txt.j2
"""


def test_external_pack_loads_and_executes(tmp_path, settings):
    from coding_harness.projects.registry import ProjectProfile
    from coding_harness.tools import build_default_runtime

    pack = _pack(tmp_path / "skills", GOOD,
                 {"templates/hello.txt.j2": "hello {{ app_name }}\n"})
    registry = build_skill_registry(tmp_path / "skills")
    assert "hello-pack" in registry
    skill = registry["hello-pack"]
    rt = build_default_runtime(settings, tmp_path / "wd")
    rt.project = ProjectProfile(name="p", repo="o/r",
                                vars={"app_name": "demo", "python_version": "3.12",
                                      "deploy_port": 8000})
    for spec in skill.tools():
        rt.register(spec)
    out = rt.dispatch("skill_hello_pack_greet", {})
    assert "out/hello.txt" in out
    assert (rt.workdir / "out/hello.txt").read_text() == "hello demo\n"


def test_external_pack_overrides_builtin(tmp_path):
    pack = _pack(tmp_path / "skills", """\
        name: ansible-cicd
        instructions: custom override
        steps: []
    """)
    registry = build_skill_registry(tmp_path / "skills")
    assert registry["ansible-cicd"].instructions() == "custom override"
    assert registry["ansible-cicd"].tools() == []


def test_prompt_only_pack(tmp_path):
    _pack(tmp_path / "skills", """\
        name: prompt-only
        description: just instructions
        steps: []
    """)
    registry = build_skill_registry(tmp_path / "skills")
    assert registry["prompt-only"].tools() == []
    assert "just instructions" in registry["prompt-only"].instructions()


def test_invalid_external_pack_skipped(tmp_path):
    _pack(tmp_path / "skills", """\
        name: broken
        steps:
          - id: x
            action: no_such_action
    """)
    registry = build_skill_registry(tmp_path / "skills")
    assert "broken" not in registry
    assert "ansible-cicd" in registry      # platform unaffected


@pytest.mark.parametrize("manifest,fragment", [
    (GOOD.replace("render_templates", "exec_python"), "unknown action"),
    (GOOD.replace("templates/hello.txt.j2", "missing.j2"), "template file missing"),
    ("""\
        name: dup
        steps:
          - id: a
            action: validate
            params:
              checks: [{name: c, tool: bash}]
              report: r.json
    """, "validation tool not allowed"),
    ("""\
        name: dup
        steps:
          - id: a
            action: validate
            params: {checks: [{name: c, tool: ansible_lint}], report: r.json}
          - id: a
            action: validate
            params: {checks: [{name: c, tool: ansible_lint}], report: r.json}
    """, "duplicate/missing step id"),
])
def test_manifest_validation_rejects(tmp_path, manifest, fragment):
    pack = _pack(tmp_path, manifest, {"templates/hello.txt.j2": "x"})
    with pytest.raises(SkillManifestError, match=fragment):
        load_pack(pack)


def test_publish_gate_requires_report(tmp_path, settings):
    """publish_pr refuses to run before its gating report exists."""
    from coding_harness.projects.registry import ProjectProfile
    from coding_harness.tools import build_default_runtime

    registry = build_skill_registry()
    rt = build_default_runtime(settings, tmp_path / "wd")
    rt.project = ProjectProfile(name="p", repo="o/r",
                                vars={"app_name": "p", "python_version": "3.12",
                                      "deploy_port": 8000})
    for spec in registry["ansible-cicd"].tools():
        rt.register(spec)
    out = rt.dispatch("skill_ansible_publish", {})
    assert "ERROR" in out and "skill_ansible_validate" in out