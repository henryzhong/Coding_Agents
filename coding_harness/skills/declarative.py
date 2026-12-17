"""DeclarativeSkill: a skill.yaml manifest interpreted by the action engine.

Manifest schema (version 1):

    name: my-skill                 # required, unique
    description: ...               # optional
    instructions: |                # prompt injected by the context manager
      ...                          # (or an instructions.md next to the manifest)
    steps:                         # optional; empty = prompt-only skill
      - id: generate               # unique within the skill
        tool: skill_my_generate    # optional; default skill_<name>_<id>
        action: render_templates   # must be a registered verb
        description: ...           # tool description shown to the model
        params: {...}              # verb parameters (validated at load)

A pack is a directory: skill.yaml + template files referenced by params.
No Python is loaded from packs — pluggability without a code-injection hole.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from ..tools.registry import ToolSpec
from .actions import ACTION_ARG_SCHEMAS, ACTIONS, VALIDATION_TOOLS, WORKFLOW_RENDERERS, run_action
from .base import Skill


class SkillManifestError(ValueError):
    pass


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise SkillManifestError(msg)


def _validate_step(step: dict, pack_dir: Path, seen_ids: set, seen_tools: set,
                   skill_name: str) -> dict:
    _require(isinstance(step, dict), f"{skill_name}: step must be a mapping")
    sid = str(step.get("id") or "")
    _require(bool(sid) and sid not in seen_ids,
             f"{skill_name}: duplicate/missing step id {sid!r}")
    seen_ids.add(sid)
    action = str(step.get("action") or "")
    _require(action in ACTIONS, f"{skill_name}.{sid}: unknown action {action!r}")
    tool = str(step.get("tool") or
               f"skill_{skill_name.replace('-', '_')}_{sid}")
    _require(tool not in seen_tools, f"{skill_name}: duplicate tool name {tool!r}")
    seen_tools.add(tool)
    params = step.get("params") or {}
    _require(isinstance(params, dict), f"{skill_name}.{sid}: params must be a mapping")

    if action == "render_templates":
        templates = params.get("templates")
        _require(isinstance(templates, dict) and bool(templates),
                 f"{skill_name}.{sid}: render_templates needs a templates mapping")
        for rel, source in templates.items():
            _require((pack_dir / str(source)).is_file(),
                     f"{skill_name}.{sid}: template file missing: {source}")
        wf = params.get("workflow")
        if wf:
            _require(wf.get("renderer") in WORKFLOW_RENDERERS,
                     f"{skill_name}.{sid}: unknown workflow renderer {wf.get('renderer')!r}")
            _require(bool(wf.get("dest")), f"{skill_name}.{sid}: workflow needs dest")
    elif action == "validate":
        checks = params.get("checks")
        _require(isinstance(checks, list) and bool(checks),
                 f"{skill_name}.{sid}: validate needs checks")
        for check in checks:
            _require(check.get("tool") in VALIDATION_TOOLS,
                     f"{skill_name}.{sid}: validation tool not allowed: {check.get('tool')!r}")
            _require(bool(check.get("name")), f"{skill_name}.{sid}: check needs a name")
        _require(bool(params.get("report")), f"{skill_name}.{sid}: validate needs report path")
    elif action in ("analyze_alerts", "upgrade_dependencies"):
        _require(bool(params.get("report")), f"{skill_name}.{sid}: needs report path")
        if action == "upgrade_dependencies":
            _require(bool(params.get("analysis")),
                     f"{skill_name}.{sid}: needs analysis path")
    elif action == "publish_pr":
        _require(bool(params.get("requires_report")),
                 f"{skill_name}.{sid}: publish_pr needs requires_report")
        wf = params.get("workflow")
        if wf:
            _require(wf.get("renderer") in WORKFLOW_RENDERERS,
                     f"{skill_name}.{sid}: unknown workflow renderer {wf.get('renderer')!r}")
            _require(bool(wf.get("dest")), f"{skill_name}.{sid}: workflow needs dest")

    return {"id": sid, "tool": tool, "action": action,
            "description": str(step.get("description") or f"{skill_name} step {sid}"),
            "params": params}


class DeclarativeSkill(Skill):
    def __init__(self, manifest: dict, pack_dir: Path):
        self.pack_dir = Path(pack_dir)
        name = str(manifest.get("name") or "")
        _require(bool(name), f"manifest in {pack_dir}: name is required")
        self.name = name
        self.description = str(manifest.get("description") or "")
        triggers = manifest.get("triggers") or {}
        _require(isinstance(triggers, dict), f"{name}: triggers must be a mapping")
        self.triggers = {
            "keywords": [str(k) for k in (triggers.get("keywords") or [])],
            "events": [str(e) for e in (triggers.get("events") or [])],
        }
        task_template = manifest.get("task_template")
        if task_template is not None:
            _require(isinstance(task_template, dict)
                     and task_template.get("role") and task_template.get("instruction"),
                     f"{name}: task_template needs role and instruction")
        self.task_template = task_template
        instructions = manifest.get("instructions")
        if not instructions:
            md = self.pack_dir / "instructions.md"
            instructions = md.read_text(encoding="utf-8") if md.exists() else self.description
        self._instructions = str(instructions)
        raw_steps = manifest.get("steps") or []
        _require(isinstance(raw_steps, list), f"{name}: steps must be a list")
        seen_ids: set[str] = set()
        seen_tools: set[str] = set()
        self.steps = [_validate_step(s, self.pack_dir, seen_ids, seen_tools, name)
                      for s in raw_steps]
        self._steps_by_id = {s["id"]: s for s in self.steps}
        self._ctx = {"pack_dir": self.pack_dir, "skill_name": name,
                     "steps": self._steps_by_id}

    def instructions(self) -> str:
        return self._instructions

    def tools(self) -> list[ToolSpec]:
        specs = []
        for step in self.steps:
            action = step["action"]
            params = step["params"]

            def dispatch(args: dict, rt, _action=action, _params=params) -> str:
                return run_action(_action, _params, args, rt, self._ctx)

            specs.append(ToolSpec(
                step["tool"], step["description"],
                ACTION_ARG_SCHEMAS[action], dispatch,
                tags=("skill", self.name)))
        return specs

    def template_whitelist(self) -> set[str]:
        out: set[str] = set()
        for step in self.steps:
            if step["action"] == "render_templates":
                out |= set(step["params"].get("templates") or {})
        return out


def load_pack(pack_dir: str | Path) -> DeclarativeSkill:
    pack_dir = Path(pack_dir)
    manifest_path = pack_dir / "skill.yaml"
    if not manifest_path.is_file():
        raise SkillManifestError(f"no skill.yaml in {pack_dir}")
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    _require(isinstance(manifest, dict), f"{manifest_path}: manifest must be a mapping")
    return DeclarativeSkill(manifest, pack_dir)