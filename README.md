# 笔阵 · 多 Agent 小说工场

## 当前主线（2026-12-30）

当前生产主线是 `pipeline/` 下的本地创作流水线，不是旧 M0 mock：

- **写作**：开书建议 → 作者确认 → 固定个人技能 `vendor/oh-story-personal-dev/` + Codex CLI 规划/正文/改稿 → 本地 Gate → 审阅/返修；创作不设十章硬上限，发布资料生成时才检查前 10 章与约 20,000 字门槛。
- **版本化设定/大纲**：`设定/**/*.md`、`大纲/**/*.md` 可编辑，保存/恢复生成不可变版本，支持历史、diff、影响提示；写作运行绑定文档 bundle 摘要。
- **审阅双轨**：批次审阅/返修 + 整书只读全局审稿；书级持久租约锁保证同书互斥、不同书可并行。
- **监督续写**：只在作者批准最新批次后按预算排队下一批；支持暂停/恢复/取消、指数退避；不自动批准、不自动发布。
- **发布**：发布资料确认 → 本机 `fanqie-auto-publish` 桥接（准备/创建/完本计划/批次/作者端只读核验）；发布工作台支持安装检测、安全下载、启动/停止、当前书隔离共享。启动准备页有“装配发布工作台”滑动开关：关闭时一键启动只处理写作环境，打开后依次检查发布器/Chrome/作者端登录。
- **市场工作台**：原生融合到新 UI，市场风向/平台雷达报告、生成任务、进度、取消、日志、资源检查都在笔阵内完成；`pipeline/market_workbench.py` 只读复用旧 runner，不再依赖 8642 旧服务。
- **观测**：结构化 JSONL 日志（递归脱敏）、`performance_checkpoints`、`GET /api/pipeline/logs`、`/api/pipeline/metrics` 聚合。
- **书名/文件夹重命名**：书桌卡片“编辑”可随时改书名；文件夹名仅在未创建平台作品、无活动任务/书锁/发布器操作时允许，移动后同步发布资料与发布器操作路径。
- **无思路/无书名建书**：书名可留空（默认用文件夹名），作者想法可留空（模型先给方向）；不改变输出 schema。
- **审阅与续写**：审稿页左右双栏，未选中时显示占位提示；已通过批次在当前正文缺失时从运行快照回退原文；最新运行取消/失败但存在已批准批次时仍可“继续生成下一批”。
- **交互**：开书建议吸顶跳转、发布工作台装配滑钮（纯控制侧）、导航活动红点、底部终端终止任务二次确认、市场风向/平台雷达合并为一个入口。
- **边界**：公网/远程 8651、Cloudflare、OS 级沙箱、审批 agent、完整插件化、独立调查模块仍后置，未启用；`market/` 与 `vendor/` 不被新流水线改写。

## 当前主流程（竖向）

```mermaid
flowchart TD
    A[登记书] --> B[建议草稿]
    B -->|作者确认| C[简报确认]
    C -->|启动规划| D[规划]
    D -->|Gate 通过| E[规划待审]
    E -->|通过| F[规划批准]
    E -->|退回/续接| D
    F -->|授权 1–3 章| G[正文]
    G -->|Gate 通过| H[批次待审]
    H -->|通过| I[批次批准]
    H -->|退回/续接| G
    I -->|继续下一批| G
    I -->|发起返修| J[返修]
    J -->|Gate 通过| K[返修待审]
    K -->|通过| L[返修批准]
    L -->|继续下一批| G
    I -->|前10章批准且≥20,000字| M[发布资料草稿]
    M -->|作者确认| N[发布资料确认]
    N -->|prepare/创建| O[平台作品]
    O -->|计划/确认批次| P[前10章提交]
    P -->|作者端只读核验| Q[作者端可读]
```

更细的写作运行、发布资料、全局审稿、监督续写、市场任务、书级锁和发布器操作状态机见 [STATE_MACHINE.md](docs/development/STATE_MACHINE.md)。

快速运行：

```powershell
python -m pipeline.server
# http://127.0.0.1:8650/
```

文档入口见 [docs/README.md](docs/README.md)。当前状态与证据见 [IMPLEMENTATION_STATUS.md](docs/development/IMPLEMENTATION_STATUS.md)、[PRD](docs/pipeline/PRD_INVESTIGATE_WRITE_PUBLISH_REVIEW.md)、[WBS](docs/pipeline/WBS_MVP.md) 和 [本地缺口实施契约](docs/development/LOCAL_MVP_GAP_PLAN.md)。运行/排障见 [RUNBOOK.md](docs/development/RUNBOOK.md)，当前架构见 [ARCHITECTURE.md](docs/development/ARCHITECTURE.md)，测试见 [TESTING.md](docs/development/TESTING.md)，API 见 [API_REFERENCE.md](docs/development/API_REFERENCE.md)，状态机见 [STATE_MACHINE.md](docs/development/STATE_MACHINE.md)，拆书/全文适配设计见 [DECONSTRUCTION_AND_FULLTEXT_ADAPTATION_PLAN.md](docs/development/DECONSTRUCTION_AND_FULLTEXT_ADAPTATION_PLAN.md)。2026-12-22 的真实平台验收事实保留在 [MVP 验收报告](docs/pipeline/MVP_ACCEPTANCE_REPORT.md)。

> 以下 M0/旧市场章节保留为历史资料；旧 `worker.engine`、`worker.runner.MockRunner`、`db/ui-demo.db` 不是新流水线事实来源。

## 已实现

- SQLite 状态库:`books / workflows / tasks / task_events / feedbacks / reviews / approvals / canon_versions / chapters / market_jobs`
- 批工作流状态机:`idle → drafting → feedback → review → revision / waiting_approval → done`
- 可配置参数:每批章节数、男/女读者数、审稿人风格、循环上限、预算、单价、自动通过分
- MockRunner:从 `fixtures/` 拷贝产物,模拟任务耗时、token 成本与产物路径
- 护栏:红牌触发返修;循环轮数、预算熔断、自动达标后等待人工确认
- 反馈合并:读者评分按男频/女频聚合,矛盾意见原样并列
- 作品工作区 git 版本化:通过/人工通过后自动 commit
- 市场风向模块:由 `OriginalMarketRunner` 调用 `codex exec`,生成 `E:/novels/风向报告/*.md`
- 平台雷达模块（已融合 oh-story）：服务侧调用 oh-story 采集脚本写 L1 榜单事实（`collection-manifest.json`）→ `aggregate-rank.js` 聚合 → 服务侧采集 L2/L3 补充来源（`hot-sources.md`）→ Codex 只读事实写报告，结构根据当前 skill 模板 + 通用底线校验 → 原子发布到 `E:/novels/平台雷达/`；当前适配番茄长篇与短篇
- 采集支撑：HTTP 快读（榜单页直读 + 字体表解码，跳过逐本详情；可用 `MARKET_HTTP_FAST=0` 关闭）、前台 Chrome（调用 oh-story 脚本，逐题材进度解析）、字体表回填与离线重解析、四开资源门槛、任务终止与进程树清理、资源遥测、同日快照复用
- 报告日志双层归档:报告绑定精简日志写入各自报告目录的 `logs/`,全量日志按执行日期写入 `.logs/YYYY-MM-DD/<module>-job-N/`
- 市场 Skill 指向本机 oh-story(`market/skill_source.py`):规范与采集脚本在调用时解析,更新本机 skill 即热更换;项目自有口径留在 `prompt/profiles/`
- 静态 UI Demo:`demo/index.html`

## 当前后置/未实现

- 拆书/导入长任务：`story-import` / `story-long-analyze` 与 TomatoNovelDownloader 的融合设计已落盘，尚未实现任务表、保活/预算/续跑。
- 设定/大纲/人物卡修改后的全文复核状态：随时编辑已实现，`needs_review` 一轮复核状态机尚未实现。
- 发布资料改名/主题变更后的全文适配：设计已落盘，尚未实现确定性改名/语义适配任务。
- 公网/远程 8651、Cloudflare、OS 级沙箱、审批 agent：按后置 PRD 保持未启用。
- 完整插件化、独立调查模块：仍后置。
- 真实平台端到端复验、干净机器真实下载/安装：需作者本人/真实环境，尚未完成。
- 旧市场 8642 工作台：仅保留历史兼容入口，新 UI 不再依赖。

## 快速运行

```powershell
cd E:\novels\multi-agent-novel-creator
python -m pipeline.server
# http://127.0.0.1:8650/

# 新流水线定向测试（当前 384 项）
python -m unittest tests.test_pipeline_skills tests.test_pipeline_codex_adapter tests.test_pipeline_runtime tests.test_pipeline_store tests.test_pipeline_publisher_gateway tests.test_pipeline_proposals tests.test_pipeline_release_profiles tests.test_pipeline_writing tests.test_pipeline_gates tests.test_pipeline_publisher_facts tests.test_pipeline_publishing tests.test_pipeline_author_verify tests.test_pipeline_workspaces tests.test_pipeline_environment tests.test_pipeline_console tests.test_pipeline_market_context tests.test_pipeline_metrics tests.test_pipeline_workspace_integrity tests.test_pipeline_remote_access tests.test_pipeline_server tests.test_pipeline_server_p1 tests.test_pipeline_server_p2 tests.test_pipeline_server_publishing tests.test_pipeline_documents tests.test_pipeline_book_locks tests.test_pipeline_observability tests.test_pipeline_publisher_setup tests.test_pipeline_global_review tests.test_pipeline_supervisor tests.test_pipeline_local_integration tests.test_pipeline_performance_smoke tests.test_pipeline_market_workbench tests.test_pipeline_settings tests.test_pipeline_book_admin -q
```

## 默认配置

见 `defaults.json`。每本书可用工作区内 `book.json` 覆盖。

## 下一步

- M1:把 `MockRunner` 换成 `CodexRunner`,接入真实 `codex exec`(可直接复用 `worker/market_runner.py` 已打磨的进程管理、JSONL 解析、超时与故障切换)
- 市场情报:按 `E:\novels\docs\市场风向与平台雷达融合方案.md` 把两个模块合并为单一「市场研究」入口
- M4:epub 拆书工作流与开书向导页
- M5:卷末工作流

## UI(接入 mock 流程)

```powershell
cd E:\novels\multi-agent-novel-creator
python -m orchestrator.server
```

打开 <http://127.0.0.1:8642>。

- 仪表盘读取 `db/ui-demo.db`
- “市场风向”页只展示/生成原有综合市场 Skill 报告，读取 `E:/novels/风向报告/番茄小说热点风向报告_*.md`，并兼容根目录历史报告
- “平台雷达”页展示/生成平台策略报告，目前提供“番茄长篇 / 番茄短篇”，新报告写入 `E:/novels/平台雷达/`
- 两个模块共用 `market_jobs` 状态表，但通过 `module=market|platform` 隔离任务和 UI
- 报告采用临时生成、结构校验、原子覆盖;重跑失败时保留上一份有效报告
- 报告页可展开查看与该报告绑定的精简生成记录
- “模型配置”页维护后台 Codex CLI 的可选自定义网关：默认不需要任何配置，直接使用本机 `codex` CLI 已有登录、模型与用户配置；填写 Base URL、API Key 和模型池并保存后才切换到自定义网关。模型既可手填，也可通过 OpenAI 兼容的 `GET {BASEURL}/models` 获取候选列表；多个模型按顺序故障切换；“重置为默认”会删除 `.lllm_config` 并恢复本机 Codex CLI。API Key 不向前端回显
- 工作进程页展示任务与事件时间线
- 审批页读取工作区生成的稿件 / 反馈包 / 摘要
- “重置演示”会重建一份停在人工审批门的 mock 流程
- 审批页只提供“确认本批,继续下一批”;确认后驱动 MockRunner 归档

API:

- `GET /api/state`
- `GET /api/market`
- `POST /api/market/generate`
- `GET /api/platform-scan`
- `POST /api/platform-scan/generate`
- `GET /api/platform-scan/resources`
- `POST /api/platform-scan/{id}/cancel`
- `GET /api/model-config`
- `POST /api/model-config`
- `POST /api/model-config/models`
- `POST /api/model-config/reset`
- `POST /api/approvals/{id}/decision`
- `GET /api/demo/reset`

## 市场 Skill 来源（本项目持有 skills/，指向本机 oh-story）

本项目自己持有 `skills/`，上游规范与采集脚本通过其中的联接读取：

```
skills/
├── references/          本项目自己的参考文件（入库）——如番茄字体对照表
└── oh-story  ->  <本机 oh-story 的 skills 目录>      目录联接，不入库
```

建立或重建联接：`python scripts/link_oh_story.py`（可自动探测本机已装位置，或 `--source` 指定）。
**上游 oh-story 更新或重装后，重跑一次这个脚本即可整体热更换**，本项目自己的文件不受影响。

- 分析规范：`story-long-scan` / `story-short-scan` 的 `SKILL.md` 与 `references/`（只读）
- 采集脚本：同一 skill 下的 `scripts/*-scraper.js`，需要 `agent-browser` 与一个 CDP Chrome；
  项目自己拉起 Chrome（`.local-tools/agent-browser` + 专用 profile），不依赖交互式同意流程
- 解析顺序：`OH_STORY_SKILLS_DIR` → `skills/oh-story` → `skills/` → 各宿主 skills 目录
  （`market/skill_source.py`，调用时解析）
- 项目自有口径：`prompt/profiles/*.md`；字体对照表：`skills/references/fanqie-font-map.json`
- 每次任务在清单里记录实际解析到的 skill 路径与 commit，便于回溯
- 详情页拿不到明文时，采集后用字体对照表回填未解析的书名
  （`market/collectors/fanqie_backfill.py`），只改产出物并留备份

当前开放 `fanqie-long` 与 `fanqie-short`，两者共享番茄榜单事实但使用不同分析规范；短篇显式借用长篇的番茄采集器（oh-story 把番茄短篇当手动输入平台）。默认采集失败即中止，防止模型拿历史印象冒充当期榜单；仅开发调试时可设 `MARKET_COLLECTOR_REQUIRED=0` 观察明确标注数据缺口的降级流程。

## 平台雷达 × oh-story 融合（2026-12-21 起）

**一次任务的数据流**

```
① L1 采集（oh-story 脚本 / HTTP 快读）→ ② 当日快照复用（同名即跳过重采）
   → ③ aggregate-rank.js 聚合（扫榜聚合.md）+ market/stats.py 确定性统计 CSV
   → ④ 服务侧 L2/L3 补充采集（fanqiehub / FanqieTracker → hot-sources.md）
   → ⑤ Codex 分析（硬禁网：network_access=false；只读事实+聚合+统计CSV+L2/L3 摘要）
   → ⑥ 通用校验（front matter/title/date + ≥3 个二三级标题 + ≥500 字 + 首行第三方来源声明）→ 原子发布
```

**证据分层**（不合成总分、不做数值加权）

| 层 | 来源 | 定位 |
|---|---|---|
| L1 | oh-story 采的官方榜单事实 + 其聚合 | 唯一事实基准，逐条带 bookId |
| L2 | fanqiehub 全站聚合（热点标签/词云/题材升降/黑马） | 解释、补充、交叉验证；不得推翻 L1 |
| L3 | FanqieTracker 逐日趋势索引（部分榜单口径） | 中期趋势参考；注明口径限制 |

冲突以 L1 为准并保留两方原值；报告主体按当前 skill 的 Phase 4 模板，另追加「大盘热度与趋势（L2/L3）」一节并逐条标注【L2 全站聚合】/【L3 外部趋势】。

**确定性统计 CSV（模型只引用、不心算）**

- `market/stats.py` 逐条解析 L1 榜单，输出 `<work_dir>/digests/stats/`：`summary.csv`（全部/阅读榜/新书榜/男频/女频/各榜单的 n、在读与字数中位/均值/分位、状态、标签、阈值计数）、`category_stats.csv`（全样本与分榜的题材统计）、`category_pivot.csv`（每题材阅读榜中位/新书榜中位对照）、`data_quality.csv`、`word_buckets.csv`、`tag_frequency.csv`、`category_top_books.csv`、`README.md`。
- 提示词强制：所有具体数字必须逐字引用 CSV 或原始事实文件的逐条字段；分榜中位用 `category_pivot.csv` 的 `reads_median_read_wan` / `reads_median_new_wan`，不得自行心算/估算，CSV 没有的指标写「未计算/无法确认」。
- 报告 front matter 之后的第一行必须是第三方来源风险声明（L2/L3 来自第三方榜单/聚合、存在不可信风险、权重较低），`validate_report` 会拒绝缺声明的报告。
- 篇幅不设上限、深度优先：鼓励逐题材/逐代表作深入剖析；可容忍一定杂音，但不得出现无法核对的书名、数字、排名或结论。
- **分析提速（2026-12-22）**：digests/stats/analysis_brief.md 把全量统计 + 每题材 Top 代表作与简介摘录压成一份（~90KB），提示词要求先整读简报、工具调用 ≤25–30 次，不再逐条重读 4 份 raw。实测分析阶段从 ~30.2 分钟降到 ~14.3 分钟（约 2.1×；tokens 19.4M→9.0M）；新的一天含采集的整任务预计从 ~39.7 分钟降到 ~24 分钟。报告从 87KB 变为 72KB，仍保留全部模板小节与 L2/L3 主要证据（词云等个别子块被合并省略）。分析超时默认上调到 3600 秒。
- **分析深度档位 `analysis_depth`（2026-12-23）**：`fast`（默认）= `analysis_brief.md` + 工具预算 25–30 次；`deep` = 恢复原始深度：工具预算放到 120+ 次、篇幅不设上限（建议 ≥4 万字 / 80KB）、必须覆盖 L2/L3 摘要的全部子块（热点标签、题材升降、黑马 Top10、上升最快、**书名词云**、L3 7/14/30 日与当期榜单/升榜）与冲突对照，不得合并省略。数字纪律与首行声明两档不变。
  - 按次指定：`POST /api/platform-scan/generate` 的 body 加 `"analysis_depth": "deep"`（省略即 `fast`）。
  - 全局默认：启动服务前设 `MARKET_ANALYSIS_DEPTH=deep`（或 `MarketRunner(analysis_depth="deep")`）。
  - 档位写入 `market_jobs.analysis_depth` 与 `run.json.analysis_depth`，便于回溯。
- **分区并行（实验，默认关）**：MARKET_ANALYSIS_FANOUT=1 可启用「男频/女频/外部 L2L3 三个子代理并行 → 主代理整合」；实测子代理输出失控（单频道 100KB+、19 分钟未收完），故默认不启用，保留开关待调优。

**当日快照复用（默认开启，非可选）**

- 目录：`<报告目录>/扫榜/<YYYYMMDD>/`，含 L1 事实、`扫榜聚合.md`、`collection-manifest.json`、`hot-sources-manifest.json`、`hot-sources.md`（沿用 oh-story 日期目录约定）。
- 同一 profile 当天已有有效快照（status=ok）→ 跳过 L1 与 L2/L3 重采，复用并报告 `snapshot_time`；坏快照（failed / 无事实文件）不算有效，允许当天重采覆盖。
- 跨天不复用；`market/snapshot_store.py` 负责读写，`market/aggregate.py` 调用 oh-story 聚合器。

**分析阶段不联网**

- `worker/market_runner.py` 与 `worker/original_market_runner.py` 均以 `--sandbox workspace-write` + `sandbox_workspace_write.network_access=false` 启动 codex（`analysis_sandbox_args()`），子命令无法联网。
- 提示词不再出现「必须访问的热点源」URL；只给事实/聚合/L2-L3 摘要路径。

## MVP v4 · 新流水线（P0–P5 验收通过；限新作前10章）

旧 M0 演示与市场情报模块继续按各自节奏存在；新流水线独立放在 `pipeline/`，默认用 `db/pipeline.db`，**不接入正在修改中的市场模块**。

- 需求基线：[PRD v4.0](docs/pipeline/PRD_INVESTIGATE_WRITE_PUBLISH_REVIEW.md) · [MVP 分步任务表](docs/pipeline/WBS_MVP.md)
- 开发入口：[目录与开发规范](docs/development/CONVENTIONS.md) · [实现状态与验收记录](docs/development/IMPLEMENTATION_STATUS.md)
- 固定技能：`vendor/oh-story-personal-dev/` 是含自定义改动的个人定制快照（提交 `8b187a7...`），**不是上游原版 oh-story**；校验：`python -m pipeline.skills_pin verify`
- 本地笔阵工作台（P1–P3 界面）：登记新书时填写一个**已存在的父目录**和**新书文件夹名**，前端先创建空工作目录，再登记并进入开书建议。真实生成 CLI 以该工作目录为 cwd；开书建议可能耗时/产生模型调用费用。
- 新书登记可选“仅写作，留在本地”或“写作后允许进入发布模块”，默认仅写作。仅写作模式下十章写完仍可停在本地，发布资料与平台接口都会拒绝；写作 Gate 自足，不依赖已安装发布器。调查模块目前未安装且独立后置，不调用也不等待市场模块。
- 默认打开“启动准备”页：列出 Python/Node/Codex CLI/模型网关/固定技能、发布器 Python、8770 服务、Chrome 9222 与作者登录的真实状态与用途；可点击安装/启动并在页内看进度条，模型 BASEURL/模型/Key 用表单配置（不回显密钥，登录与验证码仍由作者完成）。
- 生成 CLI 启动前强制使用项目 `.lllm_config` 网关：固定 `--ignore-user-config`、`--model` 与 `novel_creator` provider 参数；配置缺失或 `USE_LOCAL_CODEX` 非 `false` 时直接拒绝，不尝试官方 ChatGPT 账号。密钥只经子进程环境传递。
- 统一前端范围：书桌/开书建议/创作审阅/发布资料已适配；发布资料页包含本机发布器状态、平台作品关联，以及准备开书、确认创建、完本前 10 章计划、批次提交与回执、作者端十章只读正文核验的新入口（假网关流程已测；作者端只读真实核验 10/10 通过，其余真实写流程仍待端到端验收），旧发布器原生工作台继续共存。
- 开书建议可选参考最新平台雷达报告的现状分析结论，展示来源、报告期和 SHA-256；不勾选仍是无市场依赖的纯作者想法路径。

```powershell
python -m pipeline.server
# http://127.0.0.1:8650/
```

P1 真实开书建议与确认、P2 真实十章正文与有界继续审批、P3 发布资料/封面提示词、P4 完本模式与平台模板封面开书、P5 作者端十章正文可读均已验收；详见 [MVP 验收报告](docs/pipeline/MVP_ACCEPTANCE_REPORT.md)。读者公开、签约、返修与自动续写不在本次范围。发布器幂等定向测试与目录说明见相邻项目的 `docs/IDEMPOTENCY.md`。
