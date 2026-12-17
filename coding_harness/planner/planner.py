"""Planner: job spec -> validated task DAG. Registry-driven, four trigger paths.

L1 explicit:  job ``tasks`` (operator-authored) or ``skills`` list; each skill
              expands via its manifest ``task_template`` (no hardcoded skills).
L2 intent:    no skills/tasks given -> score the goal against each manifest's
              ``triggers.keywords``; matching skills are selected deterministically
              (auditable), else LLM planning when a live model is configured,
              else a generic coder task.
L3 events:    API/CLI map events -> skills via ``triggers.events`` and submit a
              normal job (routing lives in api/app.py + cli.py, not here).
L4 in-task:   the subagent's model calls skill tools within its role grant.

LLM planning output is parsed as strict JSON and re-validated; any failure
falls back to deterministic expansion, never to a half-parsed plan.
"""

from __future__ import annotations

import json
import logging
import re

from .plan import Plan, PlanTask

log = logging.getLogger("coding_harness.planner")

PLANNER_PROMPT_HEAD = """\
你是 coding harness 的 planner。把下面的 job 分解为子代理任务 DAG，只输出 JSON：
{"tasks": [{"id": str, "role": "iac_engineer|security_fixer|coder|reviewer",
            "instruction": str, "skill": str, "depends_on": [id],
            "deliverables": [str], "acceptance": [str]}]}
约束：
- skill 任务的 instruction 必须明确要求依次调用该 skill 的步骤工具且每步一次
  （工具序列见下方 skill 清单）。
- 禁止指示用 bash/手工文件操作替代 skill 步骤，禁止规划网络探测/依赖安装。
- 不得规划 merge 或生产部署；任务数尽量精简（1-3 个）。
"""


def _skill_catalog(skills: dict) -> str:
    lines = ["可用 skill（来自声明式注册表）:"]
    for name, skill in sorted(skills.items()):
        tools = [t.name for t in skill.tools()]
        keywords = ", ".join(skill.triggers.get("keywords") or [])
        lines.append(f"- {name}: {skill.description}")
        if tools:
            lines.append(f"  步骤工具序列: {' -> '.join(tools)}")
        if keywords:
            lines.append(f"  触发词: {keywords}")
    return "\n".join(lines)


def _task_from_template(name: str, skill, goal: str) -> PlanTask:
    tt = getattr(skill, "task_template", None)
    if tt:
        task = PlanTask(
            id=name, role=str(tt["role"]), skill=name,
            instruction=str(tt["instruction"]),
            deliverables=list(tt.get("deliverables") or []),
            acceptance=list(tt.get("acceptance") or []))
    else:
        tools = [t.name for t in skill.tools()]
        sequence = " → ".join(tools) if tools else "按清单说明执行"
        task = PlanTask(
            id=name, role="coder", skill=name,
            instruction=f"使用 {name} skill，依次调用：{sequence}。")
    if goal:
        task.instruction += f"\njob goal: {goal}"
    return task


def match_skills(goal: str, skills: dict) -> list[str]:
    """L2 keyword scoring: case-insensitive substring hits on triggers.keywords."""
    text = (goal or "").lower()
    if not text:
        return []
    scored = []
    for name, skill in sorted(skills.items()):
        hits = sum(1 for kw in (skill.triggers.get("keywords") or [])
                   if kw and kw.lower() in text)
        if hits:
            scored.append((hits, name))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [name for _, name in scored]


class Planner:
    def __init__(self, settings, llm=None, skills: dict | None = None):
        self.settings = settings
        self.llm = llm
        self.skills = skills or {}

    def plan(self, job: dict, project=None) -> Plan:
        job_id = str(job.get("job_id") or job.get("id") or "job")
        project_name = str(job.get("project") or (project.name if project else ""))
        goal = str(job.get("goal") or "")
        if job.get("tasks"):
            tasks = [PlanTask.from_dict(t) for t in job["tasks"]]
            plan = Plan(job_id, project_name, goal, tasks, source="explicit")
            plan.validate()
            return plan

        requested = list(job.get("skills") or [])
        source = "deterministic"
        if not requested:
            requested = match_skills(goal, self.skills)
            if requested:
                source = "auto-trigger"
                log.info("[planner] goal matched skills by triggers: %s", requested)
        if not requested and self.llm is not None \
                and self.settings.llm_impl in ("deepseek", "ark") \
                and self.settings.llm_api_key:
            plan = self._llm_plan(job_id, project_name, goal, job, project)
            if plan is not None:
                return plan
        tasks = []
        for skill_name in requested:
            skill = self.skills.get(skill_name)
            if skill is None:
                log.warning("unknown skill %r in job spec; skipped", skill_name)
                continue
            tasks.append(_task_from_template(skill_name, skill, goal))
        if not tasks:
            tasks = [PlanTask(id="main", role="coder", instruction=goal or "complete the job")]
        plan = Plan(job_id, project_name, goal, tasks, source=source)
        plan.validate()
        return plan

    def _llm_plan(self, job_id, project_name, goal, job, project) -> Plan | None:
        context = {"goal": goal, "skills": job.get("skills") or []}
        if project is not None:
            context["project"] = {"name": project.name,
                                  "tech_stack": project.tech_stack,
                                  "vars": project.vars}
        prompt = PLANNER_PROMPT_HEAD + "\n" + _skill_catalog(self.skills)
        resp = self.llm.chat([
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ], max_tokens=4096)
        if resp.get("error"):
            log.warning("LLM planning failed (%s); deterministic fallback",
                        resp["error"].get("class"))
            return None
        text = resp.get("text") or ""
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
            tasks = [PlanTask.from_dict(t) for t in data.get("tasks") or []]
            if not tasks:
                return None
            plan = Plan(job_id, project_name, goal, tasks, source="llm")
            plan.validate()
            return plan
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("LLM plan invalid (%s); deterministic fallback", exc)
            return None