# 笔阵 · 多 Agent 小说工场 —— 项目架构

> 版本 v1.4(2026-12-21)
> 一句话:用「配置驱动的状态机 + codex exec 无头会话 + SQLite 状态库」编排作者、读者、审稿人与辅助 Agent,把长篇小说生产拆成可观测、可审批、可回滚的流水线。
> 选型说明:凡标注【默认】的决策(队列/修订角色/前端路线)为推荐方案,已按此落笔;如需调整只改对应小节。
>
> **实现状态提示(2026-12-21 核对)**:本文是设计基线,实现已在「市场情报」方向大幅超前、在「创作流水线」方向尚未跟上。
> 平台雷达已于 2026-12-21 与 oh-story 融合(规范/采集/聚合来自本机 skill 联接,模型分析硬禁网,同日快照复用,L1/L2/L3 分层;详见 README「平台雷达 × oh-story 融合」)。
> §1.1 文件树、§6.3 API 表、§7 里程碑已按仓库实况更新;§2–§5 的设计(状态转移、数据模型、配置体系)仍以本文为准。
> 尚未实现的部分在正文中标注【未实现】。当前真实完成度见 `README.md` 的「当前状态」。

---

## 0. 总览

```
┌────────────────────────────────────────────────────────────────┐
│                          仪表盘 (Web)                           │
│    仪表盘 / 市场风向 / 平台雷达 / 开书 / 工作进程 / 审批             │
└──────────────▲─────────────────────────────────────────────────┘
               │ REST + SSE
┌──────────────┴──────────────┐    subprocess JSONL    ┌──────────────────┐
│   orchestrator (FastAPI)    │───────────────────────►│ codex exec 会话池  │
│   - 任务/API/审批/SSE        │◄───────────────────────│ (每角色独立会话)    │
└──────────────┬──────────────┘   事件流落库            └──────────────────┘
               │ 读/写                        ▲ AGENTS.md 人格 + sandbox 按角色收紧
┌──────────────▼──────────────┐        ┌──────┴──────────┐
│   SQLite (唯一事实来源)       │        │ 作品工作区        │
│   books/workflows/tasks/     │        │ E:\novels\<书名>\ │
│   events/feedbacks/          │        │ 中文创作目录 + 反馈目录  │
│   approvals/costs            │        └─────────────────┘
└─────────────────────────────┘
```

三条铁律:
1. **编排器零智能**:只做状态流转、进程管理、事件落库。所有"聪明"都在 Agent 的提示词里。
2. **数据库是唯一事实来源**:进程可死可重启,状态不丢;会话上下文活在 Codex 会话文件里,库中只存指针。
3. **Agent 互不直连**:一切协作通过 文件系统(创作资料/正文章节/读者反馈/审稿反馈)+ 数据库 传递。

---

## 1. 文件树结构

### 1.1 工具仓库(本 repo,编排器本体)

```
E:\novels\multi-agent-novel-creator\
├── ARCHITECTURE.md               # 本文档(设计基线)
├── README.md                     # 当前可运行状态与快速运行
├── defaults.json                 # M0 全局默认配置(所有书共享,book.json 可覆盖)
├── db/
│   ├── schema.sql                # 建表 DDL(见 §5,含 market_jobs)
│   ├── pen.db                    # 创作流水线库(gitignore,演示数据)
│   └── ui-demo.db                # 工作台库(gitignore)
├── orchestrator/                 # 状态层 + 零依赖 HTTP API(未用 FastAPI,uuid 化在 M2 后演进)
│   ├── server.py                 # http.server 路由、静态页挂载、市场任务调度、审批接口
│   └── state.py                  # SQLite 连接、schema 初始化、查询封装
│                                 # 【未实现】app.py / api.py / events.py(SSE)尚未拆出,统一在 server.py
├── worker/                       # 执行层
│   ├── __main__.py               # 入口:单批同步执行(MockRunner)
│   ├── engine.py                 # 批状态机:创作/阅读审稿/返修/人工确认
│   ├── runner.py                 # MockRunner 可用;CodexRunner 仅占位【未实现】
│   ├── guards.py                 # 护栏:预算熔断 / 轮数上限 / 自动达标;红牌触发返修
│   ├── merger.py                 # 反馈包合并(读者×N + 审稿 → 反馈汇总)
│   ├── market_runner.py          # 平台雷达真实执行器(codex 硬禁网 + L1/L2/L3 + 快照复用 + oh-story 聚合)
│   └── original_market_runner.py # 市场风向真实执行器(原 market_researcher, 服务侧 hot_sources)
│                                 # 【未实现】epub.py(拆书预处理)
├── skills/                       # 本项目自己的 skills 根
│   ├── references/               # 本项目参考文件(入库),如番茄字体对照表
│   └── oh-story/                 # 目录联接 → 本机 oh-story 的 skills(不入库,link_oh_story.py 重建)
├── market/                       # 市场情报采集与分析支撑
│   ├── skill_source.py           # 解析本项目 skills/ 下的 oh-story 联接(热更换,只读,不做仓库内副本)
│   ├── profiles.py               # 平台 Profile:番茄长篇 / 番茄短篇(规范与脚本指向本机 skill)
│   ├── snapshot_store.py         # 当日快照库:扫榜/<YYYYMMDD>/ 的 L1 与 L2/L3 读写、同日复用
│   ├── aggregate.py              # 调 oh-story aggregate-rank.js 出扫榜聚合.md
│   ├── stats.py                  # L1 确定性统计 CSV(summary/分榜中位/字数/标签/阈值计数),模型只引用
│   │                                 # + analysis_brief.md；MarketRunner 支持可选分区并行(MARKET_ANALYSIS_FANOUT)

│   ├── collectors/fanqie.py      # 番茄榜单采集(HTTP 快读/详情回退 + 前台 Chrome 调上游脚本)
│   ├── collectors/hot_sources.py # L2/L3 补充来源采集器(fanqiehub / FanqieTracker → hot-sources.md)
│   ├── collectors/fanqie_reparse.py   # 离线重解析未解出标题的快照
│   ├── collectors/fanqie_backfill.py  # 扫榜结果回填:用字体表补回详情页缺失的书名
│   │                                 # 字体对照表在本项目 skills/references/fanqie-font-map.json
│   ├── model_config.py           # 模型网关配置与 /models 拉取
│   ├── cancellation.py           # 任务终止与进程树清理
│   ├── resources.py              # 采集并发资源评估(1/2/4 开门槛)
│   └── telemetry.py              # 任务资源采样
├── agents/
│   └── schemas/                  # 【未实现】目录为空,结构化输出 schema 尚未落盘
├── web/                          # 工作台(6 页:仪表盘/市场风向/平台雷达/模型配置/工作进程/审批)
│   └── index.html                # 单文件页面,3 秒轮询取数;【未实现】SSE 与开书向导页
├── prompt/
│   ├── _template/                # 市场风向与平台雷达的提示词模板
│   └── profiles/                 # 项目自有市场口径(fanqie-long/short),与 skill 规范分开
├── scripts/
│   ├── new_book.py               # 建书:生成目录树 + book.json + git init + 注册 DB
│   ├── demo_m0.py                # M0 端到端演练(全 mock)
│   ├── seed_ui_demo.py           # 重建停在审批门的演示数据
│   └── link_oh_story.py          # 建立/重建 skills/oh-story 联接,并可自动探测本机安装位置
├── tests/                        # 单元测试(状态机/护栏/市场/模型配置/资源/遥测)
├── fixtures/                     # MockRunner 的预生成产物
└── demo/                         # UI demo 留档(静态页 + 截图)
```

> 与 §4 配置体系的差异:实现使用 `book.json`(JSON)而非设计稿中的 `book.yaml`,
> 配置项也落在 `defaults.json`。修改配置结构时以代码为准。
>
> 【未实现】`pyproject.toml` 与 `db/migrations/` 均未创建:`orchestrator/server.py` 零第三方依赖,
> schema 通过 `state.init_db()` 幂等执行,`market_jobs` 的增量列由 `ensure_market_job_columns()` 兼容补齐。


> 依据「小说编撰」项目约定,提示词/方法论类文档放 `E:\novels\docs\`:
> Agent 人格提示词(作者/读者/审稿人/拆书/调研)存放在 `E:\novels\docs\agents\`,
> 仓库内 `agents/loader.py` 按 `defaults.yaml` 里配置的路径加载它们。

### 1.2 作品工作区(每本书一个目录,内容与工具分离)

```
E:\novels\<书名>\
├── book.yaml                     # 本书配置(覆盖 defaults):目标字数/卷数/循环上限/预算/读者数
├── 世界观/                        # 世界观、规则、时间线、力量/社会体系
├── 角色档案/                      # 人物卡、关系、状态随剧情更新
├── 大纲/                          # 卷纲、章纲、伏笔台账(author 可改,git diff 可审)
├── 风格指南/                      # 文风样本、禁忌、平台适配风格
├── 正文章节/                      # 第01卷/第01章.md(每章单文件,git 管版本)
├── 读者反馈/                      # 男读者/、女读者/,按批次存放阅读体验
├── 审稿反馈/                      # 第XX批_NN-MM章审稿意见.md 与反馈汇总.md
├── _创作进程.md                  # 批次、修订轮次、人工确认状态
├── _记忆文档.md                  # 前情、人物状态、伏笔(作者跨批上下文)
├── 全书简介.md                    # 对外展示简介
├── 作品信息.md                    # 标题、平台、目标字数、标签、配置
├── 拆书总纲.md                    # 融合爆款的结构要素,不复制原文表达
├── sources/                      # 书源库:人工下载的 .epub + 拆书状态标记
├── reports/                      # 调研 Agent 产出:风向报告、选书清单
└── .state/                       # 本书 DB 指针、当前 workflow 快照(编排器私有)
```

### 1.3 周边目录(既有约定)

```
E:\novels\docs\                    # 提示词、方法论、说明文档(项目 AGENTS.md 约定)
E:\novels\tool\TomatoNovelDownloader…\   # 人工下载 epub 用,工具不入库
E:\novels\番茄小说热点风向报告_*.md       # 调研产物(历史存档,后续由 reports/ 接管)
```

---

## 2. 角色清单(七个,配置即人格)

| 角色 | 职责 | 会话策略 | sandbox | 写权限 |
|---|---|---|---|---|
| researcher 调研员 | 抓番茄榜单/词云 → 风向报告 → 选书清单 | 每次新会话 | **放宽(需联网)** | reports/ |
| analyst 拆书员 | epub → 世界观/角色/节奏/爽点 融合档案 | 每本书新会话 | workspace-write | 拆书总纲.md / 角色档案/ |
| author 作者 | 章节写作、按反馈修订、整卷优化、记忆维护 | 批内复用会话,跨批新会话+摘要层 | workspace-write | 正文章节/ 世界观/ 角色档案/ 大纲/ 风格指南/ _记忆文档.md |
| reader-m ×N | 男频视角初读,输出评分+意见 JSON | **永远新会话**,不读大纲 | read-only | 读者反馈/ |
| reader-f ×N | 女频视角初读,同上 | 同上 | read-only | 读者反馈/ |
| reviewer 审稿人 | 连续性/伏笔台账核对,输出红牌 | 每批新会话 | read-only | 审稿反馈/ |
| archivist 归档员 | 章节摘要、记忆文档维护、git commit | 小任务新会话 | workspace-write | _记忆文档.md git |

要点:
- 读者/审稿人**机械性失忆**:永不 resume,每次全新会话读稿,保证"初读体验"。
- 读者不读大纲和伏笔台账(信息不对称是角色扮演的一部分);审稿人全读。
- reviewer 输出固定 JSON:`{verdict: pass|red_card, issues:[{type, chapter, quote, fix_hint}], score}`。红牌 = 连续性错误/伏笔漏回收,强制转人工。
- reader 输出固定 JSON:`{score: 0-10, abandon_risk: low|mid|high, comments:[{quote, note}], tags}`。评分喂仪表盘趋势图。
- 【默认】修订由作者本人完成(批内会话上下文最顺),不设独立编辑 Agent;编辑润色留作后期可选角色。

## 2.1 市场情报双模块

- **市场风向**：保留项目原有 `prompt/_template/market_researcher.md`。由 Codex 直接访问热点词云、趋势与话题来源，生成综合判断，报告写入 `E:/novels/风向报告/`。
- **平台雷达**：承载借鉴/移植的各平台扫榜策略。当前提供番茄长篇、番茄短篇两个 Profile；采集事实后分别套用长篇/短篇规范，报告写入 `E:/novels/平台雷达/`。以后起点、晋江、七猫等都扩展为新的 Platform Profile，不回填到“市场风向”。
- 两者共享 Codex 执行、模型配置、故障切换、SQLite 任务状态和日志基础设施，但提示词、报告目录、任务 `module` 与 UI 页面相互隔离。

## 3. 三条工作流(状态机)

拓扑写死在 `engine.py`,参数全部来自 `defaults.yaml` + `book.yaml`。

### 3.1 workflow: research(调研,开书前)
```
research → report(落 reports/) → 选书清单 → [人工门①: 人工搜索+下载 epub 入书源库]
        → 拆书 fanout(每本 epub 一个 analyst 任务,可并行) → 融合档案 → done
```
触发:手动 / 每卷开卷前自动重跑。

### 3.2 workflow: batch(主循环,每批一个实例)

状态转移表(engine.py 的实现依据):

| 当前态 | 触发事件 | 动作 | 下一态 |
|---|---|---|---|
| idle | 入队一批 | 建 drafting 任务(author) | drafting |
| drafting | author 完成 | archivist 写摘要;fanout 读者×N + 审稿 | feedback |
| feedback | 全部读者完成 | merger 合并反馈包 | review |
| review | reviewer 完成 | guards 评估(红牌/均分) | loop_decide |
| loop_decide | 轮数<上限 且 红牌或均分未达标 | 修订任务(author,输入=反馈汇总) | revision |
| revision | author 完成 | 重新 fanout 读者+审稿 | feedback |
| loop_decide | 均分≥阈值且无红牌;或轮数≥上限 / 超预算 | 建审批单,流水线暂停 | waiting_approval |
| waiting_approval | 人工确认 | archivist commit | done |

MVP 不提供驳回返修:人工只在循环结束后确认。红牌会继续进入下一轮返修;轮数达 `loop_max`、预算超限或达标时进入人工确认。

### 3.3 workflow: volume_end(卷末)
```
全员 fresh-session 重读本卷(reader-m/f/reviewer 各一) → 整卷优化意见汇总
   → author 整卷优化 → [人工门③: 卷终审] → tag vXX-final → 下一卷大纲任务
```

## 4. 配置体系(两层覆盖)

```yaml
# 全局默认 defaults.yaml(仓库内)
defaults:
  batch: { chapters: 4, loop_max: 3, budget_yuan: 15 }
  readers: { male: 2, female: 2 }
  reviewer: { persona: strict }
  thresholds: { auto_pass_score: 8.5 }
  prompts_dir: prompt\_template          # 市场提示词等模板位置(随仓库管理)
  runner: { timeout_min: 30, retry: 3 }
```

```yaml
# 每本书 E:\novels\<书名>\book.yaml(覆盖全局)
book:
  title: 雾锁长河
  target_words: 300000
  volumes: 4
fusion:                       # 开书页勾选的融合书源
  - {source: 闺蜜你的男友喜欢我呢, aspect: 情感拉扯}
  - {source: 娇骨攀高枝, aspect: 女频节奏}
style: 热血爽感
batch: { chapters: 4, loop_max: 3, budget_yuan: 15 }
readers: { male: 2, female: 2 }
```

## 5. 数据模型(SQLite,单文件起步)

```sql
books(id, title, dir, target_words, status, created_at)
workflows(id, book_id, kind, state, loop_round, config_json, created_at)
  -- kind: research | batch | volume_end
tasks(id, workflow_id, role, session_id, status, prompt_ref,
      exit_code, tokens, cost_yuan, started_at, finished_at)
  -- session_id = codex 会话指针;status: queued|running|done|failed|waiting
task_events(id, task_id, seq, type, payload_json, ts)  -- codex --json 事件流
feedbacks(id, task_id, reader_role, score, abandon_risk, payload_json)
reviews(id, task_id, verdict, red_cards_json, score)
approvals(id, workflow_id, kind, payload_json, decision, decided_at)
canon_versions(id, book_id, path, git_commit, note)
```

起量(多机/多书并行)后再迁 Postgres,表结构不变;队列同理由 SQLite 轮询换 RQ,接口已抽象。

## 6. 技术架构细节

### 6.1 运行时拓扑

```
终端(两条常驻进程)
├── uvicorn orchestrator.app:app     # API + 静态页 + SSE,默认 :8642
└── python -m worker                 # 轮询 tasks 表,领取任务
      └── subprocess: codex exec --json -C <workdir> --sandbox <role>
            (并发上限 10;每任务独立会话;JSONL 逐行落 task_events)
```

### 6.2 codex runner 约定(runner.py)

- 启动:`codex exec "<任务提示>" --json --output-last-message <result> -C <工作区> --sandbox <按角色>`
- 逐行解析 JSONL → `task_events`;从中提取 `session_id` 回写 tasks(会话指针);
- token 用量 × 单价表(defaults.yaml)→ `cost_yuan`,供预算熔断与仪表盘;
- 硬超时 30 分钟,失败指数退避重试 ≤3 次,仍失败转人工(`status=failed`)。

### 6.3 API 一览(orchestrator/server.py,实现口径)

| 方法/路径 | 用途 |
|---|---|
| GET /api/state | 仪表盘聚合:当前书/工作流/任务/事件/审批/反馈/章节/审批页文件树 |
| GET /api/market | 市场风向:报告列表 + 任务队列 |
| POST /api/market/generate | 触发市场风向调研(OriginalMarketRunner) |
| GET /api/platform-scan | 平台雷达:报告列表 + 任务队列 + 可用 Profile |
| POST /api/platform-scan/generate | 触发平台雷达扫榜(MarketRunner) |
| GET /api/platform-scan/resources | 采集并发资源评估(1/2/4 开) |
| POST /api/platform-scan/{id}/cancel | 终止采集任务并清理进程树 |
| GET/POST /api/model-config | 模型网关配置读取与保存 |
| POST /api/model-config/models | 按 OpenAI 兼容 `/models` 拉候选模型 |
| POST /api/model-config/reset | 删除 `.lllm_config`,恢复本机 Codex CLI |
| POST /api/approvals/{id}/decision | 审批(MVP 只接受 approved) |
| GET /api/demo/reset | 重建停在审批门的演示数据 |

设计稿中的 `POST /api/books`(开书向导)、`GET /api/dashboard/summary`、`GET /api/tasks/{id}/events`(SSE)、
`POST /api/research`、`POST /api/sources`、`GET /api/reports/{id}` 均【未实现】:
开书目前只有 `scripts/new_book.py`,仪表盘聚合走 `/api/state`,事件走轮询而非 SSE。


### 6.4 一批的生命周期(时序)

```
人工/上批 → 入队 batch
  worker: author task(codex exec, 批内 resume)──► 逐章落 manuscripts/
  worker: archivist 写 summaries → fanout reader-m×2 / reader-f×2 / reviewer(并行,全 read-only)
  worker: merger 合并 审稿反馈/第XX批_NN-MM章反馈汇总.md + guards 评估
  ├─ 达标 → archivist git commit → 下一批入队
  └─ 未达标/红牌/超预算 → approvals 表插单 → 仪表盘红点 → 人工审批
        approve → 归档;reject【未实现】→ 设计上应转 revision 任务(带批注)回 feedback
```

### 6.5 安全边界

- 联网权限仅 researcher 一个角色;其余全部 `workspace-write` 或 `read-only`。
- 审稿人/读者 read-only,物理上写不了稿件。
- 拆书产物只提结构要素(节奏/钩子/人设公式),原文不进 canon、不进正文语料(版权风险控制)。
- git 每次状态流转自动 commit,任何 Agent 写坏可回滚。

### 6.6 技术选型与理由

| 组件 | 选择 | 理由 | 以后可换 |
|---|---|---|---|
| 编排 API | Python 3.12 + FastAPI | 子进程管理顺手,SSE 原生支持 | — |
| 队列/调度 | 【默认】SQLite tasks 表 + 常驻 worker 轮询 | 单机单用户,少一个 Redis 依赖;任务量(≤10 并发)远够 | RQ / Temporal |
| Agent 驱动 | codex exec --json 子进程 | 会话指针、事件流、sandbox 全齐 | — |
| epub 解析 | ebooklib + bs4 → 分章 txt | 拆书员按章喂上下文 | — |
| 前端 | 【默认】FastAPI 直出静态页(demo 演进),SSE 推事件 | 先跑通,后换不迟 | Next.js |
| 成本统计 | codex 事件流 token 用量 × 单价表 | 仪表盘成本磁贴数据源 | — |

## 7. 里程碑(2026-11-13 状态核对)

- **M1 单批链路(先跑通)**:new_book 建书 → author 写 1 批 → reader/reviewer 真实调用 → 反馈包落盘。CLI 触发,无 UI。
  → **未完成**:链路已通但全程 MockRunner,`CodexRunner` 仍是占位。
- **M2 审批闭环**:三护栏 + 审批 API + git 自动 commit。
  → **基本完成**,但审批按 f9848cf 收敛为「只确认、不驳回」;驳回返修路径已从 `engine.py` 移除。
- **M3 仪表盘接真数据**:五页面替换 demo 假数据,SSE 实时事件。
  → **大部分完成**:页面已读真实 SQLite;SSE 未做,前端 3 秒轮询。
- **M4 调研与拆书**:research workflow + epub 摄取 + 开书向导页。
  → **一半完成**:市场调研已真实落地并有独立模块(见 §2.1);epub 摄取与开书向导页均未开始。
- **M5 卷末工作流**:fresh-session 重读 + 整卷优化 + 卷终审。
  → **未开始**。

> 计划外但已完成的大块:市场风向 / 平台雷达双模块(番茄长篇、短篇)、模型网关与故障切换、
> 采集资源护栏与终止、报告原子发布与双层日志。其下阶段规划见
> `E:\novels\docs\市场风向与平台雷达融合方案.md`(融合为单一「市场研究」入口)。

## 8. 风险与对策

| 风险 | 对策 |
|---|---|
| 作者 Agent 长篇后文风漂移 | 跨批必新会话 + _记忆文档.md 摘要层;风格指南/ 锁定文风样本 |
| 多读者意见互相矛盾 | 反馈包由 merger 合并(不做仲裁),矛盾点列为作者"酌情"项 |
| 成本失控 | 预算字段贯穿 book.yaml/tasks/仪表盘,超预算熔断 |
| 拆书版权 | 融合档案只提炼结构要素,原文不进 canon、不进正文语料 |
| codex exec 挂死 | runner 硬超时 + 指数退避重试 ≤3 次,失败转人工 |
