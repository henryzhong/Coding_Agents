# coding_harness — 面向多项目的 Agent Coding 工程化平台

受控的通用 coding harness：**Agent 只生成候选变更，策略引擎校验，GitHub Actions
容器化验证，PR 由人工审批合并**。平台不存在任何自动合并路径。

## 更新日志（每个功能分支增量追加，最新在上）

### 2026-12-17 · `feature/architecture_docs_202612171742`
- 📄 新增 `docs/coding_harness_architecture.docx`：10 章架构与特点详解
  （九环节管线、声明式 Skill 与 actions.py 五动词详解、四层记忆/Graphiti、
  安全边界、配置/CLI/API、实测验证数据、移植溯源与已知限制）
- 🔧 新增 `scripts/build_architecture_doc.py`：文档一键再生成（代码演进后重跑即可）
- ✅ 验证：docx 读回校验（11 个一级章节 / 9 张表格）；代码零改动，测试基线不变

### 2026-12-17 · `feature/coding_harness_platform_202612171741`
- 🎉 平台首个完整版本：九环节执行管线全量落地
  （planner → scheduler → subagent → context manager → execution engine →
  tool runtime → execution controller[update state | policy engine] →
  state manager → checkpoint manager）
- LLM 提供方：DeepSeek 官方 API（`deepseek-flash` = V4.1-Flash-1214，
  fallback `deepseek-v4-pro`；thinking 默认关闭保证工具循环速度）
- 声明式 Skill 系统：`skill.yaml` + 模板文件即一个 Skill；5 个动作动词
  （`skills/actions.py`）；外部包发现/同名覆盖；L1 显式 / L2 意图 / L3 事件触发
- 内置双 Skill：ansible-cicd（Playbook 生成治理 + Vault 加密 + PR）、
  vuln-fix（Dependabot 消费 + 修复候选 + 验证闸门）
- 四层记忆 + graphiti 时序图谱（FalkorDBLite 嵌入式，免服务端）
- GitHub offline/live 双客户端 + deploy-verify / security-fix-verify 工作流生成
- FastAPI 服务 + CLI；断点续跑、事件审计、产物溯源
- ✅ 验证：selftest 18/18 · pytest 54/54 · 离线与 DeepSeek 在线 E2E 全通过

## 分支与提交规范

- 每新增一个功能：**测试通过后**建一个新分支 `feature/<功能名>_<YYYYMMDDHHMM>`
- 每个功能分支**增量修改本 README 的更新日志**（加了什么、验证结果），
  在 GitHub 上一眼可见演进历史
- **不提交敏感信息**：`.env`（API key）、`var/`（运行产物/vault 密码文件）、
  `harness.env*` 均已 gitignore；密钥只从环境读取，代码与日志零密钥

```
planner ─> scheduler ─> subagent ─> context manager ─> execution engine
                                                            │ (LangGraph step 状态机)
                                                            v
                                                       tool runtime
                                                            │
                                                            v
                                                  execution controller
                                                   ┌────────┴────────┐
                                             update state       policy engine
                                                   │            (pre/post 校验+审计)
                                                   v
                                             state manager
                                                   │
                                                   v
                                          checkpoint manager
```

两大重点模块：

- **Skills**：`ansible-cicd`（Ansible CI/CD 部署代码生成与变更治理）、
  `vuln-fix`（Dependabot 漏洞清单/过期依赖消费与修复候选生成）。
- **四层记忆 + graphiti**：L1 原始底账（只追加、内容寻址）→ L2 证据笔记
  （可推翻、带验证状态）→ L3 wiki 导航 → L4 注入索引（≤200 行/25KB）；
  graphiti 时序知识图谱跑在**嵌入式 FalkorDBLite** 上（免服务端、纯本地文件）。

## 快速开始（离线端到端，无需网络/密钥/Docker）

```bash
uv pip install --python .venv/bin/python -e ".[graphiti,ansible,dev]"

.venv/bin/python -m coding_harness.selftest                 # 18 项零网络自测
.venv/bin/python -m pytest tests -q                         # 30 项测试（含全管线 E2E）

.venv/bin/python scripts/setup_offline_demo.py              # 初始化离线 GitHub 沙箱
.venv/bin/python -m coding_harness.cli run examples/demo_job.yaml --offline
```

demo 会完整走一遍：planner 展开双 Skill 任务 → scheduler 拓扑执行 →
subagent（LangGraph ReAct 循环）→ 生成 Ansible 候选 → ansible-lint/语法校验 →
Vault 加密密钥 → feature 分支 + PR；Dependabot 清单消费 → 修复候选 → 回归验证 →
PR。产物在 `var/runs/<run_id>/`（state.json / events.jsonl / artifacts.json /
logs/run-final.json），PR 在 `var/github_offline/prs/`，每步 checkpoint 在
`var/checkpoints/`。

```bash
.venv/bin/python -m coding_harness.cli status <run_id>      # 任务状态
.venv/bin/python -m coding_harness.cli events <run_id>      # 事件/策略审计
.venv/bin/python -m coding_harness.cli resume <run_id>      # 断点续跑（跳过已完成任务）
.venv/bin/python -m coding_harness.cli memory dream         # 离线记忆整理
.venv/bin/python -m coding_harness.cli serve --port 8000    # FastAPI 服务
```

## 接真实环境

| 开关 | 默认 | 说明 |
|---|---|---|
| `CODING_HARNESS_LLM` | `deepseek` | `deepseek` \| `ark`（旧端点保留）\| `fake`（离线脚本驱动） |
| `DEEPSEEK_API_KEY` | 从 `.env` 读取 | 官方 `https://api.deepseek.com`；密钥放 gitignore 的 `.env`（模板见 `.env.example`），`describe()` 不输出 |
| `DEEPSEEK_MODEL` | `deepseek-flash` | = **DeepSeek-V4.1-Flash-1214**（“1214 版本”）；`deepseek-chat` 已弃用；fallback `deepseek-v4-pro` |
| `CODING_HARNESS_THINKING` | `disabled` | DeepSeek thinking 模式开关（`enabled`/`off` 可选）；默认关闭以保证工具循环速度与输出预算；graphiti 抽取固定关闭 thinking 走 `json_object` |
| `ARK_API_KEY` / `ARK_BASE_URL` / `ARK_MODEL` | — | 仅 `CODING_HARNESS_LLM=ark` 时生效 |
| `CODING_HARNESS_GITHUB_MODE` | `offline` | `live` 需 `GITHUB_TOKEN`（最小权限） |
| `CODING_HARNESS_GRAPHITI` | `1` | graphiti 时序图谱；`fake` LLM 下图谱只读（抽取需真 LLM） |
| `CODING_HARNESS_EMBEDDER_MODEL` / `_BASE_URL` / `_API_KEY` | 未配置 | **DeepSeek 无嵌入 API**：默认确定性 embedder；可显式接任意 OpenAI 兼容嵌入端点获得真语义检索 |
| `CODING_HARNESS_CHECKPOINT_BACKEND` | `file` | `none`/`memory`/`file` |
| `CODING_HARNESS_VAR` | `var` | 运行产物根目录（已 gitignore，含 vault 密码文件） |
| `ANSIBLE_VAULT_PASSWORD_FILE` | 自动创建 | Vault 密码文件（chmod 600）；CI 中来自 GitHub Secrets |
| `HARNESS_SECRET_<NAME>` | 离线随机生成 | 项目密钥真实值来源（如 `HARNESS_SECRET_POSTGRES_PASSWORD`） |

live 模式下：Dependabot alerts 走 GitHub API，候选变更 commit 到 feature 分支，
PR 附本地验证报告，`deploy-verify` / `security-fix-verify` 工作流在容器中做
部署、幂等（二次运行 changed=0）、回归与故障注入（SIGKILL/网络分区）验证。
Vault 密码经 GitHub Actions Secrets 注入 tmpfs 密码文件，用后即焚。

可选的真实链路冒烟（需网络与有效 DeepSeek key；密钥只从 `.env` 读取、不输出）：

```bash
.venv/bin/python scripts/smoke_graphiti_live.py --env-file .env
```

graphiti 遥测默认关闭（`GRAPHITI_TELEMETRY_ENABLED=false`，可显式覆盖）。

## 模块地图

| 管线环节 | 代码 | 要点 |
|---|---|---|
| planner | `planner/` | 显式任务 > LLM 规划（严格 JSON+校验）> 确定性 Skill 展开；DAG 环检测 |
| scheduler | `scheduler/` | 拓扑波次、重试、失败即停（可配）、resume 跳过已完成 |
| subagent | `subagent/` | 角色=提示词+工具授权+Skill 绑定；iac_engineer/security_fixer/coder/reviewer |
| context manager | `context/` | 系统提示组装、L4 注入、任务历史注入、140k 预算压缩（replace 语义） |
| execution engine | `engine/` | LangGraph 7 节点 step 状态机；recover/nudge/fallback 显式路由 |
| tool runtime | `tools/` | bash/文件/git/ansible/vault/github/memory/skill 工具；重复命令守卫、均衡截断 |
| execution controller | `controller/` | pre-tool 策略闸门 + post 审计；update_state→checkpoint 唯一写路径 |
| policy engine | `controller/policy.py` | 破坏性命令/路径沙箱/保护分支/禁合并/PR 限流/密钥明文/模板白名单/工具授权 |
| state manager | `state/` | state.json（原子写）+ events.jsonl + artifacts.json（sha256 溯源） |
| checkpoint manager | `checkpoint/` | DurableStepLog（崩溃半行修复）+ FileBackedSaver（线程安全 flush）；replay/resume |
| skills | `skills/` | **全量声明式**：skill.yaml + 模板文件即一个 Skill；内置 ansible-cicd / vuln-fix 包 + 外部包发现/同名覆盖；动作动词注册表，包是数据不是代码 |
| memory | `memory/` | 四层文件记忆（移植自已验证实现）+ graphiti（FalkorDBLite 嵌入式）；GuardedBackend 故障隔离 |
| github | `github/` | offline（本地 git+JSON 沙箱）/ live（httpx）同接口；无 merge 方法 |
| api / cli | `api/`, `cli.py` | FastAPI + argparse 共用同一个 platform facade |

## 声明式 Skill（可插拔）

一个 Skill = 一个目录：`skill.yaml` + 模板文件。**新增/修改 Skill 不需要写 Python**。

```yaml
name: my-skill
instructions: |
  注入给模型的流程说明
steps:
  - id: generate
    tool: skill_my_generate        # 可省略，默认 skill_<name>_<id>
    action: render_templates       # 必须是注册过的动作动词
    params:
      dest: out
      templates: {hello.txt: templates/hello.txt.j2}   # 即模板白名单
```

- **动作动词**（`skills/actions.py`，唯一可执行构件）：`render_templates`、
  `validate`（仅白名单校验工具）、`analyze_alerts`、`upgrade_dependencies`、
  `publish_pr`（报告闸门 → Vault → feature 分支 → PR，无 merge 动词）。
  清单只能组合动词与传参，不能引入任意 shell/Python。
- **加载**：内置包在 `coding_harness/skills/packs/`；外部包放任意目录，用
  `CODING_HARNESS_SKILLS_DIR=<dir>` 或 API/CLI 的 skills_dir 指定。
  同名外部包**覆盖**内置包（覆盖会记日志）；非法外部包跳过并告警，不拖垮平台。
- **steps 为空** = 纯提示词 Skill。
- 示例：`examples/skills/hello-pack/`（最小渲染包）。
  `CODING_HARNESS_SKILLS_DIR=examples/skills` 即可加载。
- 内置两个 Skill 本身就是声明式包，是写新包的最佳范例；工具名与旧版完全一致，
  角色授权/策略/测试无缝沿用。

### 触发分层（L1–L4，越往上越受控）

| 层 | 入口 | 机制 |
|---|---|---|
| L1 显式 | job `skills:` / `tasks:` | planner 按清单 `task_template` 确定性展开（role/instruction/deliverables/acceptance 全部来自 manifest，零硬编码） |
| L2 意图 | job 只写 `goal` | 先按清单 `triggers.keywords` 对 goal 打分自动选 skill（`plan.source=auto-trigger`，可审计）；无命中再走 LLM 规划（提示词动态列出注册表全部 skill）；再无命中回退通用 coder |
| L3 事件 | `POST /events/{event}` / `coding-harness trigger <event>` | 按清单 `triggers.events` 路由到 skill 生成 job。Dependabot webhook 指向 `POST /events/dependabot_alert`；设置 `GITHUB_WEBHOOK_SECRET` 后强制校验 `X-Hub-Signature-256` HMAC，未设则接受但审计 `signed=false`。定时巡检用 cron 调 CLI trigger 即可 |
| L4 任务内 | 模型自主 | subagent 在角色授权内调用 skill 工具，策略引擎兜底 |

```yaml
# 清单里的触发声明（新包放进去即被 L1/L2/L3 识别）
triggers:
  keywords: [漏洞, cve, dependabot, 依赖升级]
  events: [dependabot_alert]
task_template:
  role: security_fixer
  instruction: "依次调用 skill_vuln_scan → skill_vuln_fix → skill_vuln_publish..."
  deliverables: [...]
  acceptance: [...]
```

```bash
# L2：只给目标，自动选中 vuln-fix
coding-harness run job.yaml --offline        # job.yaml 只写 project + goal
# L3：事件触发（本地/定时/webhook 同一条路由）
coding-harness trigger dependabot_alert --repo local/demo-api --offline
```

事件触发也只是生成 job：仍走策略校验 + 验证 + PR 人工审批，不引入任何自动合并路径。

## 安全边界（机械强制，不靠提示词）

1. 不自动合并：客户端接口层就没有 merge 方法，`github_merge_pr` 工具调用被策略拒绝。
2. 保护分支：main/master 直提被拒（策略 + git 工具双重防线），一律 feature 分支 + PR。
3. 密钥治理：高置信密钥模式明文写文件被拒；Vault 密码只走文件/Secrets，不进参数与日志。
4. 沙箱：文件工具限制在任务 workdir；破坏性命令拒绝表宁可过度拒绝。
5. 注入防护：模板白名单 + 项目变量加载期校验；磁盘 skill 包不加载可执行代码。
6. 审计与限流：每次策略决定落 events.jsonl；PR 每仓库每小时限流（默认 5）。

## 移植溯源

checkpoint（崩溃半行修复、线程安全 flush）、消息协议（replace reducer、压缩保留
最近 16 条）、step 状态机语义（recover 不耗步、nudge 耗步、信号只追加不路由）、
四层记忆派生规则（失败→观察笔记、成功→路径 sketch、基础设施噪声过滤）均移植自
`harness_next_mem/` 的已验证实现；config 注入要求 `RunnableConfig` 注解、
`retry_policy` 等坑位有自测守护。