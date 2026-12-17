"""Context manager: everything the model sees is assembled here.

System prompt = role prompt + project profile + skill instructions
              + L4 injected memory index + task-relevant history (L1/graphiti).

The injection budget is hard-capped (L4 <= 25KB) and every injection is
adoption-logged so offline dream can correlate inject -> adopt -> outcome.
"""

from __future__ import annotations

import json

BASE_RULES = """\
你是 coding harness 平台中的受控执行 agent。硬性边界：
- 只产出候选变更；合并永远由人工审批，禁止尝试 merge。
- 不直接写保护分支（main/master），一律 feature 分支 + PR。
- 密钥必须走 Ansible Vault 加密，禁止明文写入文件或日志。
- 文件操作限制在任务 workdir 内；破坏性命令会被策略引擎拒绝。
- 完成任务后必须调用 finish(result, summary)；纯文本回复不算完成。
- 每一步：先一句 THOUGHT，再一个工具调用。
- Skill 的每个步骤必须用对应的 skill_* 工具完成；禁止用 bash/write_file
  手工替代 skill 步骤。bash 只用于辅助查看，不要用 bash 探测网络或安装依赖。
- 不要重复已经成功的步骤；skill 工具返回成功后立即进入下一步。
"""


class ContextManager:
    def __init__(self, settings, memory=None, project=None, spec=None,
                 skills: dict | None = None):
        self.settings = settings
        self.memory = memory
        self.project = project
        self.spec = spec
        self.skills = skills or {}

    def build_system(self, state: dict) -> str:
        parts = [BASE_RULES]
        if self.spec is not None:
            parts.append(f"# 角色: {self.spec.name}\n{self.spec.system_prompt}")
        if self.project is not None:
            profile = {
                "project": self.project.name,
                "repo": self.project.repo,
                "tech_stack": self.project.tech_stack,
                "vars": self.project.vars,
                "secrets": self.project.secrets,
                "protected_branches": list(self.project.protected_branches),
            }
            parts.append("# 项目档案\n```json\n"
                         + json.dumps(profile, ensure_ascii=False, indent=2) + "\n```")
        for skill_name in (self.spec.skills if self.spec else []):
            skill = self.skills.get(skill_name)
            if skill is not None:
                parts.append(f"# Skill: {skill_name}\n{skill.instructions()}")
        if self.memory is not None:
            injected = self.memory.injected_context()
            if injected:
                parts.append('<injected_memory source="fourlayer">\n'
                             + injected + "\n</injected_memory>")
                self.memory.log_adoption("inject_l4", {"chars": len(injected),
                                                       "task": state.get("task_id")})
            hint = f"{self.project.name if self.project else ''} {state.get('instruction', '')}"
            task_ctx = self.memory.task_context(hint)
            if task_ctx:
                parts.append("<task_history>\n" + task_ctx + "\n</task_history>")
                self.memory.log_adoption("inject_task_context",
                                         {"chars": len(task_ctx),
                                          "task": state.get("task_id")})
        return "\n\n".join(parts)

    def build_assignment(self, state: dict) -> str:
        deliverables = state.get("deliverables") or []
        lines = [
            "<task>",
            f"task_id: {state.get('task_id', '')}",
            f"instruction: {state.get('instruction', '')}",
        ]
        if deliverables:
            lines.append("deliverables (必须全部产出并验证):")
            lines.extend(f"  - {d}" for d in deliverables)
        lines.append(f"workdir: {state.get('workdir', '')}")
        lines.append("完成后调用 finish(result='done'|'failed', summary=...)。")
        lines.append("</task>")
        return "\n".join(lines)