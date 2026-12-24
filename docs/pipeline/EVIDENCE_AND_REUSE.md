# 调研证据与复用清单

- 配套需求：[调查—写作—发布—审查返修流水线 PRD v4.0（MVP 真实验收基线）](PRD_INVESTIGATE_WRITE_PUBLISH_REVIEW.md)
- MVP 分步任务：[分步任务表](WBS_MVP.md)
- 固定技能基线：[oh-story-personal-dev 固定记录](SKILL_BASELINE_PERSONAL_DEV.md)
- 调查日期：2026-12-21；按作者 2026-12-22 补充口径复核（Asia/Shanghai）
- 性质：只读源码、现有文档与本地运行环境调查。未执行正文生成、发布、开书、平台返修、清空草稿或服务重启；未修改相邻项目。

## 1. 调查范围与快照

| 对象 | 调查时的位置/版本 | 说明 |
|---|---|---|
| 笔阵主仓库 | `E:\novels\multi-agent-novel-creator`，Git HEAD `b6d7e32` | 工作树已有大量未提交修改与新增模块，尤其市场融合、技能联接和 `skills/references`。调查以当前工作树为准，不把 HEAD 当作全部能力 |
| 发布助手 | `E:\novels\fanqie-auto-publish`，版本常量 `0.4.0`，Git HEAD `361bd84` | 工作树有大量未提交修改和新增文件（`web_static` 构建产物、`book_visibility.py`、`draft_clear.py` 等）；来源以当前工作树为事实，不能把旧提交当已冻结生产版本 |
| **oh-story-personal-dev（作者已固定的写作基线）** | `E:\Practice\oh-story-personal-dev`，分支 `codex/personal-dev`，`skills/story/VERSION` 为 `0.13.4`，Git HEAD `8b187a7aa68ac38da1741985dde9a8c0d11d5afb`，`HEAD:skills` 树 `cf6a3a4833063296de1734555c44391f99731b38` | 复核时该仓工作树干净，`skills/` 下 359 个受控文件。**它是含自定义功能的个人整合分支，不是原上游官方 `oh-story`。** 作者已指定当前提交为唯一固定基线（见[基线记录](SKILL_BASELINE_PERSONAL_DEV.md)）。本项目 `skills/oh-story` 目前仍是指向该仓 `skills` 的目录联接；项目内不可变副本和运行时摘要校验属于 P0，尚未实现。固定身份不等于所有宿主/发布路径已由本项目实跑验收 |
| 本地运行环境 | `codex-cli 0.177.3`；Node `v22.23.2`；Python `3.11.4` | 只查询版本和 `codex exec --help`；没有用这些运行时触发真实写作或发布。版本是调查记录，不是本 PRD 锁定依赖清单 |
| 笔阵/发布服务 | 本次只读探测了本地端点 | 发布器 8770 的引导端点有响应；笔阵 8642 本次超时。未据端点状态推断平台登录、任务状态或真实提交能力 |

### 1.1 相关文档的效力

- `docs/writing-workbench/PRD_WRITING_PUBLISHING_PIPELINE.md` 与 `DSH_DEVELOPMENT_HANDOFF.md`：2026-11-12 的写作工作台设计，主张首版只使用 DSH 原生，排除 Codex 后端。它们对 DSH 的调查可作历史参考，但与本次“Codex CLI 先跑通、完整工作台后延”的决策冲突，不能作为现行执行路线。
- `ARCHITECTURE.md`、`README.md`：均已显式区分市场模块的真实现状与 M0 创作流水线的 mock 状态。旧架构中的未来接口、志愿角色等只能当设计背景，不能当已有代码。
- `fanqie-auto-publish/docs/PRD_LOCAL_EXECUTION_LAYER.md`：完整 CLI 与本地 MCP 是未来主线需求；本地没有对应交付入口。`README.md` 也说明该路线“仍为需求稿”。因此不把 MCP 工具名当当前接口。
- `fanqie-auto-publish/docs/PRD_REVISION.md` 与 `AGENTS.md`：描述返修现行规则及 2026-11-17 的最新确认，但同时标注部分真实平台链路只做了静态/构建、等待作者实测。PRD 只承诺复用规则与证据，不替作者宣称真实端到端已验收。

## 2. 笔阵（本项目）

### 2.1 市场情报已有真实能力

| 证据 | 观察 |
|---|---|
| `README.md` §当前状态、§平台雷达 × oh-story 融合 | 平台雷达已接真实采集脚本、当日快照、上游聚合、L2/L3 补充和 Codex 报告发布；说明采集来源热更换与报告校验范围 |
| `worker/market_runner.py:184-202` | `analysis_sandbox_args()` 给出 `workspace-write` 与 `network_access=false`；`validate_report` 仅校验 front matter、≥3 个二/三级标题、≥500 字符；`publish_report` 验证后原子替换 |
| `worker/market_runner.py:466-491` 等 | 真实调用 `codex exec --json`、`--skip-git-repo-check`、`--output-last-message`，包含事件与模型池处理 |
| `worker/original_market_runner.py:188-207` 等 | 原有市场风向也有真实 Codex 子进程，与平台 runner 有重复的进程/事件代码可统一抽取 |
| `market/snapshot_store.py:1-17`、`:52-105` | 快照目录按日期保存 L1、聚合、采集清单及 L1/L2/L3 补充摘要；只复用有效同日快照；清单记录 profile 与事实文件 |
| `market/aggregate.py:18-57` | Python 不实现聚合算法，调用现有 `aggregate-rank.js`；失败时保留事件并允许报告流程继续 |
| `market/skill_source.py:1-12`、`:37-75` | 当前按显式环境、项目联接、项目 skills、宿主目录顺序查找，调用时解析，定位为热更换；与固定包要求不一致 |
| `orchestrator/server.py:677-762` | 现有 GET 市场/雷达、POST 生成与取消、模型配置接口；报告页以 Markdown 返回 |
| `db/schema.sql:66-86` | `market_jobs` 只有任务状态、日志、profile、module、phase 等，不含结构化事实/结论表 |

**可复用（但不在本 MVP 接线）：** 采集脚本和 profile、快照复用/保存、聚合适配、Codex 启动经验、模型配置、报告页。作者 2026-12-22 明确该模块正在单独修改：MVP 不改、不调用、不等待、不以它作为开书前置，只留接口。上述缺口是后续接入时的问题，不纳入本轮任务表。

### 2.2 创作流水线仍是 M0 演示

| 证据 | 观察 |
|---|---|
| `README.md:9-11`、`:30-37` | 明示 `CodexRunner` 未实现、作者/读者/审稿人均为 fixtures 假产物；审批按 MVP 约定只确认不驳回，驳回路径已移除；开书向导、SSE、卷末等未实现 |
| `worker/runner.py:86-91` | `CodexRunner.run` 直接抛出 `NotImplementedError` |
| `worker/engine.py:33-42`、`:93-107`、`:134-181` | 使用 `正文章节/第XX卷/第XX章.md`，运行 MockRunner，读者/审稿后根据阈值与轮数转修订/待批准/完成；没有真实发布动作，也没有真实审稿规则 |
| `orchestrator/server.py:763-786` | `/api/approvals/{id}/decision` 拒绝 `approved` 以外的决定；确认后 `BatchEngine(..., MockRunner())` 继续并归档 |
| `db/schema.sql:2-64` | M0 表有 books/workflows/tasks/events/feedbacks/reviews/approvals/chapters；无运行版本摘要、来源哈希、Gate、发布资料版本、平台动作/回执关联等 |
| `orchestrator/server.py:26-36`、`:655-661` | 服务默认库是 `db/ui-demo.db`；`reset_demo()` 会删除该库并重建演示数据，不能把生产状态放进去 |
| `scripts/new_book.py:8-40` | 创建 `世界观/角色档案/大纲/风格指南/正文章节/读者反馈/审稿反馈` 与旧根文件，正文布局与固定技能现行平铺追踪期待不一致；不把它作为新书生产入口 |

**结论：** 可借鉴责任分离、事件、版本、循环思想，但不能在 M0 上直接打开 `CodexRunner` 就宣称完成真实流水线。审批/版本/Gate 必须重新满足本文要求。

### 2.3 当前笔阵前端

| 证据 | 观察 |
|---|---|
| `web/index.html:157-165` | 六个导航：仪表盘、市场风向、平台雷达、模型配置、工作进程、审批 |
| `web/index.html:202-294` 附近 | 首页、工作进程、审批大量读取 `DATA.book/workflow/approval` 这类 M0 数据；有读者视角、轮次、审批按钮 |
| `web/index.html:497-648` | 风向/雷达页面为真实报告内容；报告展示、生成、取消和资源检查 |
| `web/index.html:680-720` | 审批直接 POST 旧接口；3 秒左右轮询 `/api/market`、`/api/platform-scan`、`/api/state` |
| `docs/writing-workbench/demo/index.html` | 旧 DSH 讨论 demo，不连接到现行服务；只能当视觉/交互探索，不是产品能力 |

**可复用：** 既有配色、轻量本地静态形态、市场报告/模型配置交互和 API 请求习惯。
**缺口：** 书桌、版本差异审稿、资料确认、动作明细和异常核对不存在；M0 内容与真市场页面在同一单文件内，生产使用前要拆分、替换并隔离演示数据。

## 3. 发布助手（相邻项目）

### 3.1 真实发布/返修/开书能力

| 能力 | 证据 |
|---|---|
| 产品范围与限制 | `README.md:1-13`、`:30-31`、`:63-72`；`AGENTS.md:5-11`、`:38-46`。Python 3.11、Node 22；FastAPI + React/Vite + SQLite + Playwright/CDP；只使用有窗口 Chrome，无头物理开关为 0 |
| 本地稿件/作品关联 | `web.py:299-459` 的引导、本地书、看板、关联和建书/建卷路由；`web_service.py:78` 起为 `Workspace` 核心 |
| 主发布服务边界 | `web_service.py:328` `inspect`、`:363` `preview`、`:422` `plan`、`:772` `execute_batch`、`:1075` `refresh_batch_status`；路由在 `web.py:469-533` |
| 写接口会话保护 | `web.py:214-268`：每次 app 创建本地会话 token；有 Origin 时仅允许本机同源；非 GET/HEAD/OPTIONS 要求 `x-fanqie-session`；API no-store、CSP 等 |
| 发布确认/防重 | `web_service.py:772-899`：批章号必须唯一升序，确认文本必须匹配；读计划并验证未清草稿、未完成作品、稿件/配置哈希与逐章 digest；账号锁内逐章确认入账；上一项未确认不可继续 |
| 状态与批次 | `web_jobs.py:174-248`：单活动任务、线程池单 worker、停止只发取消信号、不硬杀进行中的平台操作；持久任务 ID 和查询 |
| 返修统一批次 | `web.py:179-211` 请求/确认字段；`:358-400` 返修路由；`revision_batch.py:219` 起 `run`、`:409` 起 `execute_items`；`:387-389` 需确认书名和章数 |
| 返修规则 | `docs/PRD_REVISION.md:23-49`：远程全文哈希与标题独立、mtime 不参与版本、读取失败不冒称一致、同章号覆写；`:63-83` 未知结果/不重提；`:85-98` 排期/AI 选项、已接收不等于读者版更新 |
| 开书 | `web.py:413-463` 草案/选项/封面/准备/创建/核对；`:450-455` 创建确认必须匹配书名；`book_setup.py:31-68` `BookDraft` 限制与 `require_complete`（标题、50–500 字简介、一个主分类、封面）；`:70-79` 防重复创建锁 |
| 完本模式 | `README.md:109-119`：工具识别平台“完本模式”，不设每日章数/定时日期，直接提交；提交后平台可能仍是「审核中」或「待发布」。`docs/DEVELOPMENT.md:21` 与 `runs/final-book-20261219/README.md:7-10`：一个真实验收新书为完本模式/未签约，174 章提交后是 173 章待发布＋1 章审核中、平台公开 0 章。这支持“完本且签约前读者不可见”，但不能把已有记录当本轮内容可读或最终验收已通过 |
| 平台自动封面缺口 | `book_setup.py:41` `cover_id` 字段、`:60-67` `require_complete` 要求本地封面、`:509-516` 固定点击“选择封面”并上传本地图片；`frontend/src/BookSetup.tsx:159-170` 明示封面图片单独选择、必填；发布器文档 `PRD_v1.2_BOOK_AND_VOLUME.md:56` 强调作者选图、不生成图片。当前代码**没有**平台自动封面分支，因此 PRD 将“完本模式＋平台自动封面”列为 P4 必做改动、P5 真实核验；不能直接用旧建书接口声称已支持 |
| 发布资料导入 | `frontend/src/bookMaterial.ts:1-47` 解析书名、签约模式、目标读者、主角、阅读/内容标签、简介；这是前端 TypeScript 逻辑，服务端没有同名公共解析器；只读字段/警告，不保留本 PRD 资料版本所需的全部确认状态 |
| 返修台账/目标比对 | `revision.py:38-115` 未提交状态与接管防重；`:641` 起 `run`；`batch.py:17` 确认函数、`:283` 附近批量停止规则；`scheduled.py:977-1102` 单次提交与未知写入 |

### 3.2 不能当已有能力来依赖的事项

- `docs/PRD_LOCAL_EXECUTION_LAYER.md:1-7`、`:14-25`、`:28-35`：完整 CLI → 本地 MCP 仍是需求稿；MCP 工具粒度/幂等等是拟议，不是当前 JSON-RPC 服务器。`README.md:277` 也把它列为后续规划。
- `README.md:15` 等：无头已冻结，不应在 PRD 中重新承诺。
- 开书 README 清楚写明支持长篇，短故事建书尚不支持（`:167-177`）。本文只验收番茄长篇。
- 前端可导入发布资料，不等于后端/hook 已把 `story-publish` 文件自动变成可创建 `BookDraft`；字段状态与平台候选仍需桥接和作者确认。
- 发布器仓库工作树当前有未提交改动，所以本 PRD 只把已读源码的真实形状记为调查事实；进入实现时必须记录并验证锁定快照，不能把本文件当变化的发布器 API 文档。

### 3.3 拟新增桥接能力的证据级理由

- HTTP 写接口（例如 `/api/plan`、`/api/execute/batch`）返回 `job_id`，由 `web.py:513-533` 的 `service.submit` 把任务交给内存活动上下文；接口未普遍接受或返回可检索的调用方幂等键。`RevisionRequest` 有 `client_request_id`（`web.py:179-193`），说明局部已有该思想，但不应推断所有动作都具有同等保证。
- 发布领域台账已有防重和未知保护，所以不新建平台成功账本；但“发布器已执行、调用方没收到 job_id”是受理层的任务幂等问题，单靠业务台账或前端禁点不能消除第二次 job 和草稿争夺。作者已确认这不是可选优化：如果缺失，会同时出现草稿、当前活动任务和未知提交多重冲突，使状态机增加大量补偿分支。P0 需在发布器持久受理层补通用幂等与按键查任务，并经并发/重启/响应丢失验收；做不出来就停止平台阶段，不用更多状态机分支掩盖。

### 3.4 选书拆书/下载器仅作 2.0 调研线索

- `E:\novels\tool\` 当前可见 `TomatoNovelDownloader-Win64-v2.4.13.exe`、`config.yml`、`logs/download_history.jsonl`、若干以数字命名的下载工作目录及 EPUB。抽样目录中看到 `downloaded_chapters.jsonl`、`status.json`、封面图片等产物；这仅证明本机存在可下载/已下载资料，不是其接口、许可或可再分发性的审计。
- 现有 `oh-story-personal-dev/skills/` 同时包含 `story-import`、`story-long-analyze`、`story-short-analyze` 等导入/拆书能力，本项目旧架构也设想 analyst，但当前未接成真实流水线。作者明确：选书拆书与市场报告/开书融合尚需新设计，可评估把下载器二次封装为可视化工具，但**属于 2.0，MVP 不调用、不集成**。2.0 开工前另做许可/平台条款、接口/稳定性、来源追踪和版权边界评估。

## 4. `oh-story-personal-dev` 已固定基线的行为边界

| 证据 | 观察 |
|---|---|
| `skills/story/VERSION`、仓库 HEAD、`HEAD:skills` | 作者指定的固定基线：声明版本 `0.13.4`、提交 `8b187a7...`、技能树 `cf6a3a48...`，复核时工作树干净、359 个受控技能文件。Git 提交/树是精确快照身份，版本号自身不唯一。本项目当前联接仍指向外部个人仓，项目自有副本尚未落盘 |
| `PERSONAL-DEVELOPMENT.md:3-18`、`:40-50` | 个人开发分支 `codex/personal-dev`，据其记录以官方 `v0.13.4`（upstream `e3cee31`）为基座并合入自定义能力。至少含写作风险记忆扩展到 `story-deslop`、审稿/去味分工调整、正文段间空行与首行两字缩进；自 `v0.13.2` 起采用平铺正文，移除自动卷目录识别/迁移，旧分卷项目需作者手工迁移。**因此不得称其为上游原版或未经修改的官方 0.13.4** |
| `story-long-write/SKILL.md:13-27`、`:46-61` | 动笔前必须按流程读手册/流派包；意图分流明确。开书最远停在细纲；写指定章只写点名章；日更只适用于已有正文和追踪，单轮 ≤3 章；缺前置停靠；主会话通过事务脚本维护追踪 |
| `story-long-write/references/tracking-protocol.md:15-48` | 追踪为 `追踪/` 下主状态与派生视图；`tracking_commit.js draft`、`storyctl.js chapter check/commit`；`check` 能发现提交后正文被修改的 `body_sha256` 漂移 |
| `tracking_commit.js` 多处 | `last_committed_chapter`、`body_sha256`、提交事务、锁与漂移检测是已有完成证据基础；不另写一套追踪格式 |
| `story-review/SKILL.md:7-11`、`:79-108` | 做生意/人物/一致性审稿，只诊不改；表层文字归去味；可在缺助手时降级 solo；有时会写风险总结和自身追踪，不能把“只诊不改”误解为绝对不写任何文件 |
| `story-deslop/SKILL.md:9-29`、`:58-62` | 默认按明确要求改稿，保护既定剧情；改前在书内备份；只修表达可改，涉及剧情变动需转写作并同步追踪 |
| `story-publish/SKILL.md:9-17`、`:35-63` | 调用即保存资料骨架；字段状态 `已确认/建议/待确认/待平台核实`；只读作品资料，不改设定/不启动写作；平台未知不套规则；不代替平台填表或发布 |
| 本地 `skills/oh-story` 联接属性 | `LinkType=Junction`，Target 指向外部个人开发仓库的 `skills`。这个当前联接仍会热更新；P0 必须以固定的个人提交制作项目内副本、清单与校验后才能作为流水线运行时来源 |

**采用方式：** 标准已经固定为当前 personal-dev 提交，不再等待选择或改为“候选”。P0 将全量受控资源（含共享引用和脚本）落盘为项目内不可变副本并建立逐文件 SHA-256 清单，标签明确“含自定义改动、非上游原版”；流水线不得回退到全局/宿主自动生成的同名技能，也不能因版本号同为 0.13.4 就替用官方包。固定身份解决行为来源可重现的问题，不等于质量保证：Codex 真实调用效果、问题处理、追踪一致性和与发布器共同解析的摘要，仍需 P2 在隔离副本实测；发现缺陷应阻断、修适配或由作者决定改基线，不静默换版。

## 5. 架构建议到实现的映射（非本次改动）

| 建议组件 | 起点/复用 | 真正新增的工作 |
|---|---|---|
| 写作 `CodexExecAdapter` | 以 `market_runner.py` 已验证的 CLI/JSONL/取消经验为参照；**不改正在并行修改的市场 runner，不把它作为运行时依赖** | 独立写作进程层、受约束最终消息、明确会话恢复、业务重试策略；未来市场稳定后再评估统一，不阻塞 MVP |
| 开书建议适配（无市场依赖） | 固定技能规划停靠、作者输入、可选 `MarketIntelProvider` 契约占位 | 仅预留可空报告引用（MVP 为空）；作者想法→建议/来源标签→问题卡/回答→确认版本；不生产/消费情报报告、不包含 2.0 拆书 |
| 生产业务库 | SQLite 经验与 `orchestrator/state.py` 连接方式 | 独立生产库/迁移、版本/决定/动作/幂等表；不复用演示库和 M0 审批 |
| 写作适配与 Gate | 固定技能脚本、发布器解析/质量（经网关返回事实） | 三章一批有界任务、`ContinueAuthorization` 内代理签认、十章截止、运行关联、版本清单、GateResult、人工审稿/退回；写手模型不能自批 |
| 发布资料服务 | 固定 `story-publish`、发布器材料解析/平台选项 | 20,000 字延迟触发、字段四态、封面策略/提示词、确认冻结/失效；本地图像非必填、不生图 |
| `PublisherGateway` 与发布器新能力 | 发布器本机 FastAPI 路由/`Workspace`/JobStore/`book_setup` | 先补持久幂等与按请求查询；再适配**完本模式＋平台自动封面开书**（当前代码无此分支），显示目标状态/回执与作者端可读证据；不复制浏览器流程 |
| 笔阵前端 | 当前单文件 UI 的样式和市场页面 | 拆分模块/导航重构、书桌、审稿与确认、动作/证据页；生产演示隔离 |

## 6. 调查限制

1. 这是静态源码与既有文档调查；没有对发布器运行 pytest、浏览器端到端、真实页面核对、平台开书或提交，也没有用 Codex 实际写一章。本 PRD 据此定义的是验收方案，不是验收报告。
2. 发布器工作树与本项目工作树仍有持续开发中的改动，且市场情报正在独立修改；发布器路径/版本/摘要仅是调查时点证据，实现前需另冻结其源码快照，MVP 不得修改/依赖市场模块。写作技能已由作者固定到 personal-dev 提交 `8b187a7...`，后续个人提交或同版本上游包不自动进入；项目内快照落盘与运行时校验仍待 P0 完成。
3. 未读取 `.env`、浏览器配置、Cookie、真实书正文内容或发布器/笔阵运行数据库中的业务记录；只读取了文档、源码、目录清单、版本和公开帮助。未向模型提供这些私有数据。
4. 基线固定后仍需验证实际行为：本文不把个人开发说明、某条 CLI 参数拼写、字段名或平台规则直接当成已通过验收的承诺。P2 要在隔离副本用固定输入测试锁定快照；结果不通过时记录真实缺陷并修复适配，不能改用官方原版或在文档里倒推成通过。
5. 2026-12-22 作者补充的“作家等级只能完本模式、完本未签约前读者不可见”“平台自动封面优先、作者之后可用提示词自行生图替换”“开发代理自行确认三章继续至十章”“市场情报只留接口”是产品决策与环境事实。现有发布器代码尚未自动封面分支，是否平台页面可直接自动生成需在 P4/P5 经真实接口/页面核验；若实际页面与作者描述存在差异，应报告具体阻塞，不能虚构已通过。
