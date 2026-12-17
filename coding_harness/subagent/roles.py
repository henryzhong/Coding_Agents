"""Subagent role specs: prompt + tool grants + skill bindings.

Tool grants are enforced twice: the model only sees granted tool schemas,
and the policy engine denies anything outside the grant before dispatch.
"""

from __future__ import annotations

from dataclasses import dataclass, field

FS_TOOLS = ["read_file", "write_file", "list_dir"]
GIT_TOOLS = ["git_status", "git_branch", "git_commit", "git_diff", "git_init"]
GITHUB_TOOLS = ["github_list_alerts", "github_create_branch",
                "github_commit_files", "github_create_pr",
                "github_trigger_workflow", "github_list_runs"]
MEMORY_TOOLS = ["memory_search", "memory_note"]


@dataclass
class SubagentSpec:
    name: str
    system_prompt: str
    allowed_tools: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)


def default_specs() -> dict[str, SubagentSpec]:
    return {
        "iac_engineer": SubagentSpec(
            name="iac_engineer",
            system_prompt=(
                "你负责基于 Ansible 的 CI/CD 部署代码生成与变更治理。"
                "标准流程只有三步，必须依次调用这三个工具，每步一次："
                "1) skill_ansible_generate（生成候选）→ 2) skill_ansible_validate"
                "（lint+语法校验）→ 3) skill_ansible_publish（Vault 加密密钥 + "
                "feature 分支 + PR）。publish 成功后立即 finish(result='done')。"
                "禁止用 bash/write_file 手工生成或修改部署文件来替代这三步；"
                "禁止直接部署到生产；校验失败时 finish(result='failed') 并说明原因。"),
            allowed_tools=["bash", *FS_TOOLS, *GIT_TOOLS, *GITHUB_TOOLS,
                           *MEMORY_TOOLS, "ansible_lint", "ansible_syntax_check",
                           "vault_encrypt_string", "vault_decrypt_file",
                           "skill_ansible_generate", "skill_ansible_validate",
                           "skill_ansible_publish", "finish"],
            skills=["ansible-cicd"]),
        "security_fixer": SubagentSpec(
            name="security_fixer",
            system_prompt=(
                "你负责消费 GitHub Dependabot 漏洞清单与过期依赖，生成修复候选。"
                "标准流程只有三步，必须依次调用这三个工具，每步一次："
                "1) skill_vuln_scan（拉取清单+修复可用性/冲突分析）→ "
                "2) skill_vuln_fix（生成升级候选+本地回归验证）→ "
                "3) skill_vuln_publish（验证通过发 PR；失败输出失败报告与人工建议）。"
                "publish 返回后立即 finish，summary 引用其结果。"
                "禁止用 bash 探测网络/安装依赖/手工改 requirements 来替代这三步；"
                "绝不自动合并。"),
            allowed_tools=["bash", *FS_TOOLS, *GIT_TOOLS, *GITHUB_TOOLS,
                           *MEMORY_TOOLS, "skill_vuln_scan", "skill_vuln_fix",
                           "skill_vuln_publish", "finish"],
            skills=["vuln-fix"]),
        "coder": SubagentSpec(
            name="coder",
            system_prompt="你负责通用编码任务：阅读代码、实现变更、运行测试。",
            allowed_tools=["bash", *FS_TOOLS, *GIT_TOOLS, *MEMORY_TOOLS, "finish"],
            skills=[]),
        "reviewer": SubagentSpec(
            name="reviewer",
            system_prompt="你负责只读审查：检查候选变更的正确性与安全边界，输出结论。",
            allowed_tools=["read_file", "list_dir", "git_diff", "git_status",
                           "memory_search", "finish"],
            skills=[]),
    }