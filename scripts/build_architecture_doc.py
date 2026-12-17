"""Generate docs/coding_harness_architecture.docx — 架构与特点详解.

Run:  .venv/bin/python scripts/build_architecture_doc.py
Content is grounded in the actual codebase (2026-12-17 verified state).
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

DOC_PATH = ROOT / "docs" / "coding_harness_architecture.docx"


def _set_fonts(doc: Document) -> None:
    normal = doc.styles["Normal"]
    normal.font.name = "PingFang SC"
    normal.font.size = Pt(10.5)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "PingFang SC")
    for name in ("Heading 1", "Heading 2", "Heading 3"):
        style = doc.styles[name]
        style.font.name = "PingFang SC"
        style.element.get_or_add_rPr()
        rfonts = style.element.rPr.get_or_add_rFonts()
        rfonts.set(qn("w:eastAsia"), "PingFang SC")
        style.font.color.rgb = RGBColor(0x1F, 0x3B, 0x57)


def h(doc, level, text):
    doc.add_heading(text, level=level)


def p(doc, text, bold=False):
    para = doc.add_paragraph()
    run = para.add_run(text)
    run.bold = bold
    return para


def bullet(doc, text):
    doc.add_paragraph(text, style="List Bullet")


def code(doc, text):
    para = doc.add_paragraph()
    run = para.add_run(text)
    run.font.name = "Menlo"
    run.font.size = Pt(9)
    run.element.rPr.rFonts.set(qn("w:eastAsia"), "PingFang SC")
    para.paragraph_format.left_indent = Pt(14)
    para.paragraph_format.space_after = Pt(6)
    return para


def table(doc, headers, rows):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    for i, head in enumerate(headers):
        cell = t.rows[0].cells[i]
        cell.text = head
        for run in cell.paragraphs[0].runs:
            run.bold = True
    for row in rows:
        cells = t.add_row().cells
        for i, val in enumerate(row):
            cells[i].text = str(val)
    doc.add_paragraph()
    return t


def build() -> Path:
    doc = Document()
    _set_fonts(doc)

    # ---------------------------------------------------------------- 封面
    title = doc.add_heading("coding_harness 架构与特点详解", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub = p(doc, "面向多项目的 Agent Coding 工程化平台 · 声明式 Skill · 四层记忆 + Graphiti")
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    meta = p(doc, "版本 0.1.0 · 2026-12-17 · 依据已验证代码与实测结果编写")
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.add_paragraph()

    # ---------------------------------------------------------------- 目录
    h(doc, 1, "目录")
    for line in [
        "1. 平台概述与设计理念",
        "2. 总体架构：九环节执行管线",
        "3. 执行管线模块详解",
        "4. 声明式 Skill 系统（重点：skills/actions.py）",
        "5. 四层记忆模块与 Graphiti 时序知识图谱",
        "6. GitHub 集成与变更治理",
        "7. 安全边界（机械强制）",
        "8. 配置、CLI 与 API",
        "9. 验证体系与实测数据",
        "10. 移植溯源与已知限制",
    ]:
        p(doc, line)

    # ---------------------------------------------------------------- 1
    h(doc, 1, "1. 平台概述与设计理念")
    p(doc, "coding_harness 是一套通用 coding harness / 面向多项目的 Agent coding 工程化平台。"
           "核心设计理念是一条可控变更链路：")
    code(doc, "Agent 生成候选变更 → 策略引擎校验 → GitHub Actions 容器化验证 → PR 人工审批合并")
    p(doc, "平台在任何层面都不存在自动合并路径：GitHub 客户端接口层没有 merge 方法，"
           "策略引擎对 merge 类工具调用直接拒绝。Agent 的产物永远是“候选”（candidate），"
           "合并决策权保留给人。")
    bullet(doc, "多项目：项目注册表（projects.yaml）按项目钉住仓库、技术栈、部署变量、密钥名单与保护分支，"
                "生成与校验按项目差异化输出，避免覆盖人工定制。")
    bullet(doc, "工程化：全链路事件审计（events.jsonl）、产物溯源（sha256）、每步 checkpoint、"
                "崩溃续跑、预算守卫、失败分类。")
    bullet(doc, "可插拔：Skill 是声明式数据包（skill.yaml + 模板），触发知识也在清单里；"
                "加一个包 = 加一种能力 + 它的触发条件，零代码改动。")
    bullet(doc, "技术栈：Python 3.12+ · LangGraph 1.x · FastAPI · Ansible（core/lint/Vault）· "
                "GitHub Actions/API · Graphiti（FalkorDBLite 嵌入式）· DeepSeek API（deepseek-flash = V4.1-Flash-1214）。")

    # ---------------------------------------------------------------- 2
    h(doc, 1, "2. 总体架构：九环节执行管线")
    code(doc,
         "JobSpec(项目+目标)\n"
         "  → Planner(任务DAG, L1-L3触发) → Scheduler(拓扑波次/预算/重试/续跑)\n"
         "    → Subagent(角色=提示词+工具授权+Skill绑定)\n"
         "      → ContextManager(系统提示组装+L4记忆注入+压缩)\n"
         "        → ExecutionEngine(LangGraph step 状态机)\n"
         "          → ToolRuntime(bash/文件/git/ansible/vault/github/memory/skill)\n"
         "            → ExecutionController ─┬→ update state → StateManager → CheckpointManager\n"
         "                                     └→ PolicyEngine(pre/post 校验+审计)")
    p(doc, "ExecutionController 是每步之后的分叉点：update state 分支是引擎进度写入 StateManager "
           "的唯一路径，且每次状态更新后紧跟 checkpoint 落盘；policy engine 分支在工具执行前做授权闸门、"
           "在产物注册时做密钥扫描。两个分支的每次决定都写入审计日志。")
    table(doc, ["环节", "代码位置", "一句话职责"], [
        ["planner", "planner/", "job → 受校验的任务 DAG；触发知识全部来自 skill 清单"],
        ["scheduler", "scheduler/", "拓扑波次执行、重试、失败即停、resume 跳过已完成"],
        ["subagent", "subagent/", "角色规格 + 单任务全管线装配（runner）"],
        ["context manager", "context/", "提示词组装、记忆注入、消息协议与压缩"],
        ["execution engine", "engine/", "LangGraph 7 节点 step 状态机与显式路由"],
        ["tool runtime", "tools/", "工具注册/分派/行为守卫"],
        ["execution controller", "controller/", "pre-tool 策略闸门 + update_state→checkpoint"],
        ["policy engine", "controller/policy.py", "8 类声明式安全规则 + 产物扫描"],
        ["state manager", "state/", "state.json / events.jsonl / artifacts.json"],
        ["checkpoint manager", "checkpoint/", "DurableStepLog + FileBackedSaver 双层"],
        ["skills", "skills/", "声明式包 + 动作动词注册表 + 加载器"],
        ["memory", "memory/", "四层文件记忆 + graphiti 时序图谱"],
        ["github", "github/", "offline/live 同接口客户端 + Actions 工作流生成"],
        ["api / cli", "api/, cli.py", "FastAPI 与 argparse 共用 platform facade"],
    ])

    # ---------------------------------------------------------------- 3
    h(doc, 1, "3. 执行管线模块详解")

    h(doc, 2, "3.1 Planner：注册表驱动的任务规划")
    bullet(doc, "三级来源：显式 tasks（操作者编写）> 显式 skills / 意图自动选择 > LLM 规划。"
                "LLM 输出按严格 JSON 解析并重新做 DAG 校验（重复 id、悬空依赖、环检测），"
                "任何失败回退确定性展开，绝不使用半解析的计划。")
    bullet(doc, "零硬编码：展开模板（role/instruction/deliverables/acceptance）来自各 skill 清单的 "
                "task_template；LLM 提示词动态列出注册表全部 skill 的描述、步骤工具序列与触发词。")
    bullet(doc, "plan.source 标记来源（explicit / deterministic / auto-trigger / llm），可审计。")

    h(doc, 2, "3.2 Scheduler：拓扑波次与失败治理")
    bullet(doc, "按依赖拓扑分波执行；波内默认串行，可配 max_parallel_tasks 线程池并行。")
    bullet(doc, "每任务可配 retries；失败即停（continue_on_error 可配）——安全闸门失败不得级联到下游发布。")
    bullet(doc, "resume：StateManager 已记录 done 的任务直接跳过（task_skipped_resume 事件）。")

    h(doc, 2, "3.3 Subagent：角色化装配")
    bullet(doc, "四个内置角色：iac_engineer / security_fixer / coder / reviewer。"
                "角色 = 系统提示词 + 工具授权集 + Skill 绑定。")
    bullet(doc, "工具授权双重强制：模型只看到被授权工具的 schema；策略引擎在分派前再拒绝越权调用。")
    bullet(doc, "reviewer 特例：只读角色，工作目录为整个 run 的 workdir 根，可跨任务审查兄弟任务产物。")
    bullet(doc, "runner 为每个任务装配独立沙箱 workdir（从项目 source_dir 种子复制），"
                "并绑定 project/github/memory/controller 到工具运行时。")

    h(doc, 2, "3.4 ContextManager：模型所见即此处组装")
    bullet(doc, "系统提示 = 平台硬边界规则 + 角色提示 + 项目档案(JSON) + Skill instructions + "
                "L4 注入记忆（≤25KB 硬上限）+ 任务历史（L1/graphiti 检索）。")
    bullet(doc, "每次注入记 adoption 日志（inject_l4 / inject_task_context），供离线 dream 做"
                "“注入→采纳→结果”相关性分析。")
    bullet(doc, "消息协议（移植自已验证实现）：assistant content=None 规范、tool_call id 兜底、"
                "nudge 合并避免连续 user 回合、压缩保留最近 16 条工作集、replace 语义表达压缩"
                "（追加无法表达“新历史取代旧历史”）。")

    h(doc, 2, "3.5 ExecutionEngine：LangGraph step 状态机")
    code(doc,
         "START → prepare → call_model ─[route_model]─┬→ run_tools → observe ─┬→ call_model\n"
         "                 ^                          ├→ recover ─[route]─────┤\n"
         "                 │                          ├→ nudge ───────────────┘\n"
         "                 │                          └→ finalize → END\n"
         "                 └────────────── call_model ←──────────(observe 续跑)")
    bullet(doc, "7 节点：prepare / call_model / run_tools / observe / recover / nudge / finalize。"
                "路由只读 next_action；signals 是只追加审计通道，绝不用于路由。")
    bullet(doc, "reducer 语义：trace/signals 追加合并；messages 支持 replace 载荷（压缩）。"
                "checkpoint 每步落盘，载荷可序列化（活对象走 configurable，不进 State）。")
    bullet(doc, "错误分类路由：transport/rate_limit/server → recover（指数退避、降级短超时、"
                "连续错误达阈值切换 fallback 模型且保留对话）；fatal 4xx → finalize(config)。")
    bullet(doc, "协议守卫：空回复 nudge 重试（上限 2）、纯文本回复 nudge（上限 2）后判 protocol 失败；"
                "步数预算（默认 40）与墙钟 deadline 双守卫；预算告警在剩 3/1 步时注入。")
    bullet(doc, "RetryPolicy 只挂 run_tools（幂等工具的瞬时故障）；LLM 错误刻意不用 RetryPolicy——"
                "切换模型优于盲重试。finalize 产出 run-final.json、登记产物、写记忆 episode。")
    bullet(doc, "跨进程续跑：持久化 deadline_wall（epoch），resume 时重建 monotonic  deadline。")

    h(doc, 2, "3.6 ToolRuntime：注册表 + 行为守卫")
    table(doc, ["工具组", "成员", "守卫"], [
        ["shell", "bash", "破坏性命令策略拒绝；同命令连续 3 次 DENIED；超时≤600s；输出 40/60 头尾均衡截断（12k）"],
        ["文件", "read_file / write_file / list_dir", "路径沙箱（workdir 内）；读 200KB 上限；明文密钥策略拒绝"],
        ["git", "git_status/branch/commit/diff/init", "保护分支直提拒绝（策略+工具双防线）"],
        ["ansible", "ansible_lint / ansible_syntax_check", "仅本地 lint+语法；部署/幂等/故障注入在 CI 容器验证"],
        ["vault", "vault_encrypt_string / vault_decrypt_file", "密码只走 ANSIBLE_VAULT_PASSWORD_FILE，绝不进参数/日志"],
        ["github", "alerts/branch/commit_files/create_pr/trigger_workflow/list_runs", "无 merge 工具；PR 限流/保护分支策略前置"],
        ["memory", "memory_search / memory_note", "search 记 adoption；note 落 L2 observation"],
        ["skill", "由各声明式包动态生成", "动词白名单 + 模板白名单 + 报告闸门"],
    ])

    h(doc, 2, "3.7 ExecutionController 与 PolicyEngine")
    bullet(doc, "pre_tool：策略闸门，决定 allow/deny/require_approval，每次决定落 policy_decision 事件。")
    bullet(doc, "update_state：引擎进度 → StateManager → CheckpointManager.append，崩溃永远留下可恢复前缀。")
    bullet(doc, "register_artifact：产物注册前后置扫描，高置信密钥明文 → require_approval 并标记 review。")
    table(doc, ["规则", "触发", "决定"], [
        ["destructive_command", "rm -rf /、mkfs、dd of=/dev/、pipe-to-shell、fork bomb 等正则拒绝表", "deny（宁可过度拒绝）"],
        ["path_sandbox", "write_file 目标解析后不在 workdir 内", "deny"],
        ["secret_plaintext", "高置信密钥模式（ark-/ghp_/github_pat_/AKIA/私钥块/xox*）写入非 Vault 内容", "deny"],
        ["branch_protection", "git/github 直写 main/master；PR head 为保护分支", "deny"],
        ["no_auto_merge", "任何 merge 类调用", "deny（硬边界）"],
        ["pr_rate_limit", "同仓库 1 小时内 PR 数 ≥ 限额（默认 5）", "deny"],
        ["template_whitelist", "生成模板不在清单白名单", "deny"],
        ["tool_permission", "工具不在角色授权集", "deny"],
        ["secret_plaintext(产物)", "产物扫描命中密钥明文", "require_approval"],
    ])

    h(doc, 2, "3.8 StateManager 与 CheckpointManager")
    bullet(doc, "StateManager 三通道：state.json（原子替换写）、events.jsonl（只追加事件journal）、"
                "artifacts.json（sha256+字节数溯源）。")
    bullet(doc, "DurableStepLog：每步一行 JSON；崩溃留下的半行在读取时忽略、在下次追加前修复，"
                "latest() 永远返回最新完整 checkpoint；支持 history / replay(seq) / resume。")
    bullet(doc, "FileBackedSaver：继承 LangGraph InMemorySaver 并镜像到磁盘 pickle。"
                "两个已验证修复被保留：_flush 持锁 + 每次写入唯一临时名（多线程 put_writes 竞争会"
                "杀死健康 run）；不可 pickle 属性跳过而非致命。")
    bullet(doc, "双层互补：saver 负责进程内 time-travel/interrupt；DurableStepLog 负责跨进程恢复，零第三方依赖。")

    # ---------------------------------------------------------------- 4
    h(doc, 1, "4. 声明式 Skill 系统（重点：skills/actions.py）")
    p(doc, "Skill 系统经历了从硬编码 Python 类到全量声明式的重构：一个 Skill = 一个目录"
           "（skill.yaml + 模板文件），新增/修改 Skill 不需要写 Python。两个内置 Skill"
           "（ansible-cicd、vuln-fix）本身就是声明式包，是写新包的最佳范例。")

    h(doc, 2, "4.1 清单 schema（skill.yaml）")
    code(doc,
         "name: my-skill                # 必填，注册表内唯一\n"
         "description: ...              # 给 L2 意图匹配/LLM 规划看\n"
         "triggers:\n"
         "  keywords: [漏洞, cve, ...]   # L2 关键词打分\n"
         "  events: [dependabot_alert]  # L3 事件路由\n"
         "task_template:                # L1 确定性展开（planner 零硬编码）\n"
         "  role: security_fixer\n"
         "  instruction: \"依次调用 skill_vuln_scan → ...\"\n"
         "  deliverables: [...]\n"
         "  acceptance: [...]\n"
         "instructions: |               # 注入 subagent 的流程说明\n"
         "  ...\n"
         "steps:                        # 空 = 纯提示词 Skill\n"
         "  - id: scan\n"
         "    tool: skill_vuln_scan     # 可省略，默认 skill_<name>_<id>\n"
         "    action: analyze_alerts    # 必须是注册过的动作动词\n"
         "    description: ...          # 展示给模型的工具描述\n"
         "    params: {...}             # 动词参数（加载期校验）")

    h(doc, 2, "4.2 actions.py：动作动词注册表（唯一可执行构件）")
    p(doc, "actions.py 是声明式系统的安全核心：清单只能组合注册动词并传参，永远不能引入任意 "
           "Python/shell。动词逻辑从原硬编码 Skill 1:1 迁移并参数化，行为等价由原有测试守护。")
    table(doc, ["动词", "职责", "关键参数", "安全约束"], [
        ["render_templates", "包内模板 + 项目变量 → 候选文件；可选渲染 CI 工作流",
         "dest / templates{输出:模板文件} / defaults / workflow{renderer,dest,vars}",
         "模板文件必须存在于包内（加载期校验）；Jinja2 StrictUndefined；defaults 支持 {var} 引用且项目变量优先；产物统一以换行结尾（lint 规则）；workflow renderer 限注册表"],
        ["validate", "跑白名单校验工具 → 报告 JSON + passed 闸门",
         "checks[{name,tool,args}] / report / extra",
         "tool 仅限 ansible_lint / ansible_syntax_check；报告含各检查 exit/output；passed=全部 exit 0"],
        ["analyze_alerts", "消费 Dependabot 清单 → 修复可用性/冲突分析",
         "report / requirements",
         "live 模式才查 PyPI 修复版本可用性；冲突检测基于 packaging 解析当前 pin；无修复版本标记 no-fix-available"],
        ["upgrade_dependencies", "生成候选版本 pin + 本地回归验证",
         "analysis / analysis_step / requirements / report / tests",
         "只升级 action=upgrade 的包；无 tests 目录时静态判定；验证失败 passed=false，下游 publish 被闸门拦截"],
        ["publish_pr", "报告闸门 → Vault 加密 → feature 分支/commit → PR",
         "requires_step / requires_report / on_failure / vault / branch_prefix / include_prefixes / include_files / workflow / title / body / attach_checks",
         "报告缺失→ERROR 指向前置步骤工具；passed=false→失败报告+人工建议（不发 PR）；密钥只走 Vault；无 merge 能力；pr_created 事件+产物审计"],
    ])
    p(doc, "publish_pr 的治理细节：")
    bullet(doc, "闸门：requires_report 不存在 → 返回 ERROR 并点名前置步骤工具名（如 skill_ansible_validate）；"
                "报告 passed=false → 输出 published=false + 原因；配置了 on_failure 时落失败报告文件与人工处理建议。")
    bullet(doc, "Vault：逐个项目密钥加密（值来自 HARNESS_SECRET_<NAME> 环境变量，缺省离线随机生成并如实标注来源）；"
                "密码文件 chmod 600，路径绝对化；encrypt 子进程剥离环境变量避免双 vault-id 冲突。")
    bullet(doc, "发布：branch_prefix 支持 {app_name} 等变量格式化；include_prefixes 目录扫描 + include_files 显式清单；"
                "PR 附验证报告（checks），live 模式另发验证报告评论；pr_created 事件供 PR 限流策略计数。")
    bullet(doc, "模型侧参数 schemas 由动作固定（ACTION_ARG_SCHEMAS），步骤不能扩宽——"
                "render_templates 只接受 templates 子集选择，publish_pr 只接受 branch 覆盖。")

    h(doc, 2, "4.3 加载器：发现、校验、覆盖")
    bullet(doc, "内置包随包发布（skills/packs/）；外部包经 CODING_HARNESS_SKILLS_DIR / API / CLI 指定目录发现。")
    bullet(doc, "同名外部包覆盖内置包（可插拔契约），覆盖记日志；非法外部包跳过并告警，不拖垮平台；"
                "非法内置包直接抛错（那是打包 bug）。")
    bullet(doc, "加载期校验矩阵：未知动词、重复 step id / 工具名、模板文件缺失、非白名单校验工具、"
                "未知 workflow renderer、task_template 缺 role/instruction —— 全部拒绝加载。")
    bullet(doc, "包是数据不是代码：不从包目录加载任何 Python，堵死模板注入/命令注入 hole。")

    h(doc, 2, "4.4 触发分层（L1–L4）")
    table(doc, ["层", "入口", "机制"], [
        ["L1 显式", "job skills: / tasks: / API", "planner 按清单 task_template 确定性展开，最可控，适合 CI/定时/人工指令"],
        ["L2 意图", "job 只写 goal", "triggers.keywords 对 goal 大小写不敏感子串打分自动选（source=auto-trigger，可审计）；无命中→LLM 规划（动态目录）→通用 coder 兜底"],
        ["L3 事件", "POST /events/{event} / CLI trigger", "按 triggers.events 路由成 job；Dependabot webhook → /events/dependabot_alert；GITHUB_WEBHOOK_SECRET 设置后强制 X-Hub-Signature-256 HMAC（错签/缺签 401），未设接受但审计 signed=false；cron 调 CLI 即定时巡检"],
        ["L4 任务内", "模型自主", "subagent 在角色授权内调用 skill 工具，策略引擎兜底"],
    ])
    p(doc, "事件触发只是生成 job：仍走策略校验 + 验证 + PR 人工审批，不引入任何自动合并捷径。"
           "注入保持渐进披露：planner 只看 name/description/triggers，完整 instructions 只注入给"
           "选中该 skill 的 subagent。")

    h(doc, 2, "4.5 两个内置 Skill 的端到端流程")
    p(doc, "ansible-cicd（受控的智能 Playbook 生成与变更治理）：", bold=True)
    code(doc,
         "skill_ansible_generate  白名单模板(site.yml/inventory/group_vars/systemd/compose)\n"
         "                        + deploy-verify.yml 工作流\n"
         "skill_ansible_validate  ansible-lint + syntax-check → validation-report.json\n"
         "                        (幂等/部署/故障注入由 CI 容器验证, 不在本机)\n"
         "skill_ansible_publish   Vault 加密 3 密钥 → iac/<app>-<ts> 分支 → commit → PR")
    p(doc, "vuln-fix（漏洞清单/过期依赖消费与修复候选）：", bold=True)
    code(doc,
         "skill_vuln_scan     Dependabot alerts → 修复版本可用性/依赖冲突 → analysis.json\n"
         "skill_vuln_fix      候选 pin 升级 + pytest 回归 → fix-report.json\n"
         "skill_vuln_publish  通过 → security/fix-<ts> 分支 + security-fix-verify.yml + PR\n"
         "                    失败 → failure-report.json + 人工处理建议, 不发 PR")

    # ---------------------------------------------------------------- 5
    h(doc, 1, "5. 四层记忆模块与 Graphiti 时序知识图谱")
    table(doc, ["层", "载体", "特性"], [
        ["L1 原始底账", "transcripts/*.jsonl", "只追加、内容寻址（sha256 id）、永不改写；episode 含 outcome/project/task 元数据"],
        ["L2 证据笔记", "notes/*.md", "rule+evidence+source_transcript_ids+validation_status(observation/rule/hypothesis)+warning；可被 dream 复核推翻"],
        ["L3 wiki", "wiki/", "导航/呈现层，dream 重建"],
        ["L4 注入索引", "MEMORY.md", "≤200 行 / 25KB 硬上限；每次任务注入系统提示"],
    ])
    bullet(doc, "在线派生规则（A/B 验证过）：失败 episode → L2 observation 笔记（低置信、证据链）；"
                "成功 episode → 按任务 slug 的 success sketch（同题新成功覆盖）；"
                "基础设施噪声（429/容器故障等正则）只留 L1，不污染 L2。")
    bullet(doc, "dream() 离线整理：对照 L1 底账复核 L2 笔记（有证据的 observation 升级 hypothesis）、"
                "重建索引；adoption.jsonl 记录注入/检索/模型切换，供相关性分析。")
    bullet(doc, "Graphiti 层：episode → 实体/关系时序图谱，按项目 group_id 隔离；"
                "检索结果反哺 task_context 与 search。存储为嵌入式 FalkorDBLite"
                "（redislite.AsyncFalkorDB，进程内、单文件持久化、免 Docker/服务端）；"
                "驱动层可切换 Neo4j。")
    bullet(doc, "工程细节（实测修复）：所有 graphiti IO 跑在单一持久事件循环（嵌入式异步客户端绑定首个循环）；"
                "db 路径绝对化；关闭时 drain 后台任务；PostHog 遥测默认关闭。")
    bullet(doc, "LLM/嵌入接线：实体抽取走 DeepSeek（json_object 模式 + thinking 强制关闭——"
                "DeepSeek 不支持 json_schema，默认开思考会烧输出预算并截断 JSON）；"
                "DeepSeek 无嵌入 API，默认确定性哈希 embedder（词法级），可显式配置第三方嵌入端点升级语义检索。")
    bullet(doc, "故障隔离：GuardedBackend 包裹所有记忆调用，任何记忆故障降级为安全默认值并记录 errors，"
                "绝不中断执行；fake LLM 下图谱只读（抽取需真 LLM）。")

    # ---------------------------------------------------------------- 6
    h(doc, 1, "6. GitHub 集成与变更治理")
    bullet(doc, "统一接口双实现：OfflineGitHub（本地真实 git 仓库 + PR/运行 JSON 沙箱 + alerts fixture）"
                "与 LiveGitHub（httpx + GITHUB_TOKEN，contents API 提交、PR 附验证报告评论）。"
                "CODING_HARNESS_GITHUB_MODE 一键切换，Skill 零改动。")
    bullet(doc, "接口层无 merge 方法；live 客户端限速处理（rate-limit 头显式报错）、token 只存内存。")
    bullet(doc, "deploy-verify 工作流（Jinja2 生成）：ansible-lint → syntax-check → docker compose 起 "
                "PG/Redis → 首次部署 → 幂等断言（二次运行 changed=0）→ 回归冒烟 → 故障注入"
                "（SIGKILL 进程崩溃 + 网络分区恢复）→ Vault 密码 tmpfs 注入用后即焚 → 日志上传。")
    bullet(doc, "security-fix-verify 工作流：依赖 dry-run 冲突检查 → 安装 → pip-audit 审计 → "
                "import 构建检查 → pytest 回归。")
    bullet(doc, "Vault 密码链路：本地开发 chmod 600 密码文件；CI 中来自 GitHub Actions Secrets，"
                "运行时写 /dev/shm 临时文件，always 步骤擦除；仓库只含加密块。")

    # ---------------------------------------------------------------- 7
    h(doc, 1, "7. 安全边界（机械强制，不靠提示词）")
    table(doc, ["边界", "强制点"], [
        ["不自动合并", "客户端无 merge 方法 + no_auto_merge 策略拒绝 + PR 永远 human_review_required"],
        ["保护分支", "策略 branch_protection + git 工具当前分支检查，双重防线"],
        ["密钥治理", "secret_plaintext 写入拒绝 + 产物扫描 require_approval + Vault 密码只走文件/Secrets + describe() 不含密钥 + .env gitignore"],
        ["沙箱", "文件工具 workdir 限制 + 破坏性命令拒绝表（宁可过度拒绝）"],
        ["注入防护", "模板白名单 + StrictUndefined + 项目变量加载期校验 + skill 包不加载可执行代码 + 动词参数 schema 固定"],
        ["审计与限流", "每次策略决定落 events.jsonl + PR 每仓库每小时限流 + 产物 sha256 溯源"],
        ["webhook", "GITHUB_WEBHOOK_SECRET HMAC 校验；未设签名时审计 signed=false"],
    ])

    # ---------------------------------------------------------------- 8
    h(doc, 1, "8. 配置、CLI 与 API")
    h(doc, 2, "8.1 关键环境变量")
    table(doc, ["变量", "默认", "说明"], [
        ["CODING_HARNESS_LLM", "deepseek", "deepseek | ark（旧端点保留）| fake（离线脚本驱动）"],
        ["DEEPSEEK_API_KEY", ".env 读取", "官方 https://api.deepseek.com；密钥放 gitignore 的 .env"],
        ["DEEPSEEK_MODEL", "deepseek-flash", "= DeepSeek-V4.1-Flash-1214；fallback deepseek-v4-pro"],
        ["CODING_HARNESS_THINKING", "disabled", "思考模式默认关（工具循环速度/输出预算）；可 enabled"],
        ["CODING_HARNESS_GITHUB_MODE", "offline", "live 需 GITHUB_TOKEN"],
        ["CODING_HARNESS_SKILLS_DIR", "空", "外部声明式 skill 包目录"],
        ["CODING_HARNESS_GRAPHITI", "1", "graphiti 开关；fake LLM 下图谱只读"],
        ["CODING_HARNESS_EMBEDDER_*", "空", "第三方嵌入端点（DeepSeek 无嵌入 API）"],
        ["CODING_HARNESS_CHECKPOINT_BACKEND", "file", "none | memory | file"],
        ["CODING_HARNESS_VAR", "var", "运行产物根（gitignore，含 vault 密码文件）"],
        ["GITHUB_WEBHOOK_SECRET", "空", "设置后事件端点强制 HMAC 签名"],
        ["HARNESS_SECRET_<NAME>", "离线随机", "项目密钥真实值来源"],
    ])
    h(doc, 2, "8.2 CLI")
    code(doc,
         "coding-harness run examples/demo_job.yaml --offline   # 全管线离线 demo\n"
         "coding-harness run examples/goal_only_job.yaml        # L2 意图触发(只给 goal)\n"
         "coding-harness trigger dependabot_alert --repo local/demo-api --offline  # L3\n"
         "coding-harness resume <run_id>                        # 断点续跑\n"
         "coding-harness status/events <run_id>                 # 状态/审计\n"
         "coding-harness skills                                 # 注册表+触发声明\n"
         "coding-harness memory search <q> | memory dream       # 记忆检索/整理\n"
         "coding-harness serve --port 8000                      # FastAPI\n"
         "coding-harness selftest                               # 18 项零网络自测")
    h(doc, 2, "8.3 API")
    bullet(doc, "POST /jobs · GET /jobs · GET /jobs/{id} · GET /jobs/{id}/events · POST /jobs/{id}/resume")
    bullet(doc, "POST /events/{event}（L3 事件路由，Dependabot webhook 入口 /events/dependabot_alert）")
    bullet(doc, "GET /skills · GET /memory/search · POST /memory/dream · GET /policy/audit · GET /health")
    bullet(doc, "job 后台线程执行（引擎同步设计）；API 与 CLI 共用同一个 CodingHarness facade，无第二套编排实现。")

    # ---------------------------------------------------------------- 9
    h(doc, 1, "9. 验证体系与实测数据")
    table(doc, ["验证", "结果（2026-12-17 实测）"], [
        ["零网络自测 selftest", "18/18 通过（reducer/checkpoint 崩溃修复/策略拒绝/压缩/工具守卫/引擎全循环等）"],
        ["pytest 套件", "54/54 通过（单元 + 声明式校验矩阵 + 触发层 + 离线全管线 E2E + API/webhook 签名矩阵）"],
        ["离线 E2E（双 Skill）", "done；2 个 PR 均 checks.passed=true + human_review_required；3 个 Vault 加密块；每任务 checkpoint + L1/L2 记忆落盘"],
        ["DeepSeek 在线 E2E", "done，66.23s：LLM 规划 3 任务（含自发 review gate）；ansible 4 步/7.9s、vuln-fix 4 步/7.1s、review 12 步通过"],
        ["L2 意图触发在线", "goal-only job → auto-trigger 选中 vuln-fix → done，13.78s，4 步发 PR"],
        ["graphiti 真实抽取", "DeepSeek 抽取 episode 实体关系成功，检索返回 4 条事实（如 'demo-api encrypts secrets with Ansible Vault'）"],
        ["外部包插拔", "CODING_HARNESS_SKILLS_DIR=examples/skills → hello-pack 注册并自动生成工具"],
    ])
    bullet(doc, "测试守护的关键回归：config 注入必须 RunnableConfig 注解（字符串注解会静默禁用注入）、"
                "checkpoint 半行修复、多线程 flush 无竞争、压缩 replace 语义、策略拒绝矩阵、"
                "manifest 校验拒绝矩阵、webhook 签名矩阵。")

    # ---------------------------------------------------------------- 10
    h(doc, 1, "10. 移植溯源与已知限制")
    h(doc, 2, "10.1 移植溯源")
    bullet(doc, "checkpoint（崩溃半行修复、线程安全 flush）、消息协议（replace reducer、压缩保留最近 16 条）、"
                "step 状态机语义（recover 不耗步、nudge 耗步、信号只追加不路由）、四层记忆派生规则"
                "（失败→观察笔记、成功→路径 sketch、基础设施噪声过滤）均移植自 harness_next_mem 的已验证实现；"
                "工具层摆脱了旧 Harbor/v1 耦合，重写为本地沙箱实现。")
    h(doc, 2, "10.2 已知限制")
    bullet(doc, "graphiti 语义检索质量：未配置第三方嵌入端点时为确定性哈希 embedder（词法级）；"
                "实体抽取本身已是真实 DeepSeek 链路。")
    bullet(doc, "live GitHub 模式代码就绪但未对真实仓库实测（需 GITHUB_TOKEN 与目标仓库）。")
    bullet(doc, "Ansible 幂等性/容器部署/故障注入只在生成的 CI 工作流中验证，本机仅 lint+语法"
                "（设计如此：不在操作者机器上部署）。")
    bullet(doc, "Ark 旧端点保留为可选提供方，其 CodingPlan 订阅已过期（2026-12-17 确认）。")

    DOC_PATH.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(DOC_PATH))
    return DOC_PATH


if __name__ == "__main__":
    path = build()
    print(f"written: {path} ({path.stat().st_size} bytes)")