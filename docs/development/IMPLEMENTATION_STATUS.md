# 实现状态与阶段验收记录

基线日期：2026-12-22。状态只陈述已实际拿到证据的结果；未勾选项不表示完成。

## P0：工程验收完成（2026-12-22）；当前进入 P1

| WBS | 交付 | 实现位置 | 证据状态 |
|---|---|---|---|
| P0-01 | 固定个人定制技能快照、来源/许可/清单/校验 | `vendor/oh-story-personal-dev/`、`pipeline/skills_pin.py`、`scripts/pin_oh_story_snapshot.py` | 359 个受控文件已物化；清单外层 SHA-256 `9bba814d...` 固定在代码；7 项定向单测通过（改动文件、加缓存、删文件、换清单均拒绝） |
| P0-02 | 独立写作 Codex 执行适配器与结果信封 | `pipeline/codex_adapter.py`、`pipeline/contracts.py`、`pipeline/process_utils.py` | 用真实子进程运行的假 CLI 验证协议、事件、token、超时、取消、无最后消息、非零退出、显式 session 恢复；未改写市场 runner；16 项通过 |
| P0-03 | 生产 SQLite 存储、迁移、事件、命令幂等、版本、有界继续授权 | `pipeline/store.py`、`pipeline/migrations/001_initial.sql`、`pipeline/authorizations.py` | 临时库测试迁移/落盘/内容寻址/事件/命令冲突/十章累计与 Gate/撤销/过期/代理边界；12 项通过 |
| P0-04a/b/c | 发布器持久幂等、按请求查询、常驻唯一索引、HTTP 键上下文、前端请求头 | `fanqie-auto-publish/fanqie/idempotency.py`、`web_jobs.py`、`web_service.py`、`web.py`、`frontend/src/api.ts` | 9 项新定向 pytest 通过：持久同键、载荷/类型冲突、旧表迁移、同键并发、终态/重启重放、活动任务锁、中断不自动重跑、HTTP 头/请求体冲突、按请求只读查 job。前端构建通过。**未重启正在运行的发布器进程；真实平台未执行** |
| P0-05 | 发布器业务契约与内存假网关 | `pipeline/publisher.py` | 5 项单测通过；假能力名称/备注明确 fake；不代表真实发布器已具备完本自动封面 |
| P0-06 | 笔阵 v4 只读 UI + API 壳 | `pipeline/server.py`、`pipeline/status.py`、`web/pipeline_v4/` | 6 项单测通过：health/overview/capabilities、真实空态、无假按钮、CSP、未知 API 404、POST 无写入口、非回环拒绝 |

### P0 验证命令与结果

```powershell
# 主仓，Python 3.11 标准库
python -m unittest tests.test_pipeline_skills tests.test_pipeline_codex_adapter tests.test_pipeline_store tests.test_pipeline_publisher_gateway tests.test_pipeline_server -v
# 46 tests OK（7+16+12+5+6）

# E:\novels\fanqie-auto-publish，使用已有 .venv
.\.venv\Scripts\python.exe -m pytest tests\test_idempotency.py -q
# 9 passed

# E:\novels\fanqie-auto-publish\frontend
npm run build
# tsc -b && vite build 成功，产物写入 fanqie/web_static/
```

### 边界与未完成

- P0-01 的旧 `skills/oh-story` 联接仍存在且市场模块还在使用；新流水线只经 `pipeline.skills_pin.load_project_snapshot()` 读取 `vendor`，不会读取该联接。未删除旧联接，避免影响并行工作。
- P0-04 已实现 HTTP 请求键中间件和前端每次主动 POST 的 `Idempotency-Key`；真正跨用户点击重试的稳定键由后续网关持久化提供。没有用模拟 UI 替代真实平台验收。
- 发布器有一段较宽的既有测试运行出现 20 项失败、22 项通过。失败栈集中在并行改动的 `Reader.read_completion/completed`、`SimpleNamespace.wait_for_function`、`batch` 语义测试夹具，与本轮幂等代码无关；未修改这些无关代码，**不宣称发布器全量回归通过**。本轮新定向 9 项全过。
- P0 没有执行真实开书、发布、平台返修、真实 Codex 写作或修改真实书稿。P4 的真实发布器自动封面/完本开书分支尚未实现。

## 后续阶段

### P1：完成（2026-12-22，`complete`）；当前进入 P2

| WBS | 交付 | 实现位置 | 证据状态 |
|---|---|---|---|
| P1-00 | 市场接口保持空边界 | `pipeline/proposals.py`（无市场依赖）、`BookProposalVersion.market_intel_ref=None` | 服务测试在无市场模块/报告环境完成新书→建议→回答→确认；没有调用或修改市场模块 |
| P1-01 | 开书建议 schema、生成器边界、校验、模型网关适配 | `pipeline/schemas/book_proposal.schema.json`、`pipeline/proposals.py`、`pipeline/codex_runtime.py`、`pipeline/codex_adapter.py` | **真实 Codex 生成通过**：2 次真实输出，第一次直接通过严格校验；第二次模型输出把推荐写成“选项：理由”，唯一前缀规范化为选项原文后通过。模型网关参数读取现有 `.lllm_config`（`DeepSeek-V4.1-Flash`），密钥仅进子进程环境；Codex 0.177 的 `web_search` 工具已显式禁用，兼容第三方网关。3 项运行时配置测试 + 16 项适配器测试通过 |
| P1-02 | 问题回答、版本历史、作者确认 | `pipeline/proposals.py`、`pipeline/migrations/002_proposal_inputs.sql` | 8 项单测：草稿/回答新版本、旧版 superseded、必须回答或显式采纳推荐、确认/重放、新旧版本隔离、无市场引用 |
| P1-03 | 本机写 API、会话/同源/Idempotency-Key、P1 界面 | `pipeline/server.py`、`web/pipeline_v4/` | 5 项 API 测试：写鉴权/同源/幂等、书目录校验、生成→回答→确认、未答阻断、未知路由；静态 JS 语法检查通过。新书目录必须已存在，不创建示例正文 |
| P1-04 | 真实作者输入 → 真实 Codex 建议 → 回答 → 确认的验收记录 | 工作台 + 真实 Codex + 隔离 HTTP 流程 | **通过。** 首次默认 CLI 模型被账号拒绝；改用项目模型网关后一次真实生成直接通过。另一次真实生成的输出被“推荐附解释”严格校验拒收后，代码增加唯一前缀规范化；将该真实 `proposal.last.json` 回放至完整 HTTP API：登记书 → 生成 v1（3 方向、6 个问题）→ 保存 6 个回答为 v2 → 显式确认（不自动采纳推荐）→ `confirmed`，`market_intel_ref=null`，版本历史 2 条。证据在 `.local-tools/p1-real-acceptance/`（gitignore，含真实正文建议，不提交公共包） |

P1 定向测试命令（全部新流水线合计 **63 项通过**）：

```powershell
python -m unittest tests.test_pipeline_proposals tests.test_pipeline_runtime tests.test_pipeline_server_p1 -v
node --check web/pipeline_v4/app.js
```

P2 阶段门已通过；P3 为 `in_progress`，P4–P5 为 `planned`（见 `pipeline/status.py`）。

### P2：基础实现开始（`in_progress`，未验收）

| WBS | 已实现 | 证据/缺口 |
|---|---|---|
| P2-01 | `pipeline/writing.py` 的 `WritingRunService`：已确认提案才能启动；规划或 1–3 章连续正文/改稿；结果任务包含固定 `vendor` 内 `story-long-write` 路径、个人基线声明、`market_intel_ref:null` 与禁止发布说明 | 包内容/范围边界由 `tests/test_pipeline_writing.py` 检验。**包内还没有执行期的完整技能正文/流程手册注入，也没有真实写作实跑** |
| P2-02 | 迁移 `003`/`004`/`006`：运行记录、queued→running、显式 session/事件/tokens/envelope；隔离 `CODEX_HOME` 不加载全局技能；一次执行不可重跑；`followup` 为 author/interrupted/blocked 新建关联 run，恢复原 session、带作者回复、线程来源可查。`pipeline/server.py` 已接入队列/后台执行/Gate/跟进 API | 7 项假适配器状态/续接测试 + 2 项 HTTP API 集成测试通过。**真实 Codex 规划已实际写盘**：第一次无技能读取权限停在 awaiting_author；第二次修 `--add-dir` 后仍被只读沙箱拒绝；第三次加 Windows 沙箱后真实生成 15 个设定/大纲文件但 **600 秒超时→interrupted**（不得算通过）。显式续接同一 session 成功但 resume 未继承写沙箱，返回 blocked、未补写细纲；已加 `-c sandbox_mode=...`，尚未复验，不自动重试 |
| P2-03 | `pipeline/gates.py` + `scripts/publisher_parser_facts.py` + 迁移 `005_gate_evaluations.sql`：发布器原解析器摘要、固定 `tracking_commit.js check --strict`、追踪状态 `body_sha256` 按各自口径核验；`reopen_blocked` 可对从未通过且因检查器口径缺陷阻断的 run 留痕重判；通过/阻断均持久 | 5 项 Gate 单测 + 2 项桥接验收。**真实规划 Gate 通过**（10 个细纲、0 正文、artifact-70295b…，awaiting_review）。**真实正文 Gate 通过**：真实 run-574c0eac… 由 Codex 写出第1–3章并提交追踪；初版 Gate 误把“整文件字节 SHA-256”与“发布器规范化段落摘要”相比而同报 3 条 BODY_HASH_MISMATCH；按既定口径修正为各自核验并经 `reopen_blocked(reason=GS-01)` 重判 → `pass`，Artifact `artifact-99b93d34e8af490499e99184ad2b60fa`，run `awaiting_review`。旧阻断证据仍在；稿件未被改动 |
| P2-04/05 | `WritingRunService.review`、`start_drafting`、`followup`；API `/writing-runs/{id}/review`、`/start-drafting`、`/followup`、`/books/{id}/continue-authorizations`。规划必须先 approved 才能建首批正文；正文继续必须带有效授权、紧接且最多3章，并由 `ContinueAuthorizationService` 记代理签认 | 10 项写作服务单测通过。**真实链条**：规划批准 → 第1–3章真实完成/Gate → 授权 `continue-a5b364120c03421083b4713a81b15d92` → 第4–6章真实完成（Artifact `artifact-61ce5f…`）→ 第7–9章 run-68df3579fd3746b2bff549199e28e3ac 真实完成：约2003/2019/2040字，checkpoint，正文 Gate `pass`、Artifact `artifact-4802989913ce436eb94e88b8e9d26bdc`、awaiting_review → 代理签认并创建第10章 queued `run-e5229180097f4318a81a9141ae298b8f`，授权 approved_count=9/remaining=1。**第10章尚未执行** |

尚未实现：文件/追踪 Gate（发布器解析与质量事实、`tracking_commit.js check` 绑定版本）、审阅/退回命令及 UI、把 `ContinueAuthorization` 与真实 run/Gate 接入、后台任务调度和重启恢复、真实 Codex 规划/三章正文运行。P2-G 未通过，不能开始真实十章写作或进入 P3。

全部新流水线定向测试现为 **84 项通过**（新增“退回改稿后按作者回复续接”测试）。

**P2 完成（2026-12-22）：** 第1–3章（Artifact `artifact-99b93d…`）、第4–6章（`artifact-61ce5f…`）、第7–9章（`artifact-480298…`）、第10章（`run-e5229180…`，约2173字，Artifact `artifact-9d5fe1cc5e89426b8e0295e243215968`）均由真实 Codex 写出并通过正文 Gate，已落盘 **10 章**。四次运行返回 checkpoint，未发布、未登录平台；tokens 统计不是账单（第10章统计 7,931,942）。继续授权 `continue-a5b364120c03421083b4713a81b15d92` 最终 approved_count=10/remaining=0/exhausted=true，开发代理确认第10章并停止，无后继 run；尝试继续第11章被 `AuthorizationError: 累计批准超过授权上限` 拒绝。**门槛计数口径：** 发布器只数汉字为 17,003，不是本 PRD 的门槛口径；固定技能追踪 `wordcount_records[*].actual`（visible_chars_v1）逐章 2042/2082/2105/2096/2431/2115/2003/2019/2040/2173，合计 **21,106**，已达到约 20,000 的 P3 触发条件。P2 审阅界面已接入真实运行/审阅/续接 API，并补齐作者退回后按回复续接的路径（单测）；尚未对真实十章逐一做浏览器点击验收或真实退回改稿，列入 P5 全链路人工验收范围。

**真实规划里程碑（2026-12-22）：** 修复续接沙箱后，从真实 `blocked` run 续接同一 session（run-185133316f6144c9b3333a2618d057d1），保留原设定/大纲并补齐 `大纲/细纲_第001章.md` 至 `第010章.md`，返回 `checkpoint`（未写正文、未发布），规划 Gate 实测通过并进入 `awaiting_review`。该运行 token 统计记录为 5,390,029（适配器从事件取最大值），尚未进行成本核算。下一阶段需作者审阅规划并授权正文；不能直接把 awaiting_review 当成批准。

```powershell
python -m pipeline.server
# 默认 http://127.0.0.1:8650/ ，P1 本地工作台
```

### P3：完成（2026-12-22，`complete`）

- 新增 `pipeline/migrations/007_release_profiles.sql` 与 `pipeline/release_profiles.py`：按固定技能追踪 `visible_chars_v1` 且只统计已 approved + 有 Artifact 的章节；当前真实十章的已批准计数 21,106；同一书已有 draft/confirmed 时不重复生成。
- `parse_release_material` 解析真实 `story-publish` 文件四行头、书名基础字段、封面提示词、阅读/内容标签、简介与待确认项；初稿非空字段为 `suggested`、空为 `pending`，封面策略固定为 `platform_auto_cover`。3 项解析单测通过。
- 已定义 `ReleaseProfileService.generate()`（真实 Codex + 固定 `story-publish`，独立 `CODEX_HOME`、必须实际产出 `发布资料-番茄小说.md` 且包含封面提示词）与 `confirm()`（校验文件摘要/必填、冻结、旧确认 superseded）；`update_draft()` 接收作者补全字段，不改原始生成文件。
- **真实生成与确认证据（2026-12-22）**：对验收书十章实际调用真实 Codex + 固定 `story-publish`，成功写出 `发布资料-番茄小说.md`（6223 字节），生成字段与 460 字封面提示词；模型正确没有编造作者未定的书名/笔名/标签/简介，而是保留空字段并把候选项写入「待作者确认」。因此草稿 `release-c6971292…` 起初停在待作者处理，确认被必填校验拒绝（符合预期）。解析器空书名跨行吞字段已修正并可从未改动原文件重解析。P3 UI（字段编辑/封面提示词/确认落档）与服务 API 已接。验收作者已补全：书名《退场之后，我重新入局》、笔名“笔阵验收”、女频、职场婚恋、乔宁/赵闻、候选标签、266 字简介；**现场真实确认成功，`release-c6971292…` v1 → `confirmed`，确认时间 2026-12-22T15:01:13+08:00，策略 `platform_auto_cover`，封面提示词 460 字，原始模型文件 SHA 未改**。仍缺：真实发布器字段候选/预检对接、浏览器端点击验收、真实失效/刷新场景与 P3-G，因此 P3 保持 `in_progress`。
- 新增 `pipeline/publisher_http.py` 薄 HTTP 客户端：只连本机、从运行中发布器 bootstrap 读能力与会话，能只读获取标签候选/任务/按幂等键查任务，写操作统一通过 Idempotency-Key；不会直接访问发布器数据库/Cookie。**准备真实预检时 8770 回环拒绝连接，故没有取得真实平台候选，也没有调用任何写接口**。客户端仅通过编译检查，尚无 mock HTTP 集成测试，运行中的旧发布器进程是否支持新能力必须以其 bootstrap 值为准。

**P3 收口（2026-12-22，`complete`）：** 本任务用发布器已有 `.venv` 启动本地 8770（`.fanqie/web-recovery-preview`），加载新增 bootstrap 能力声明后实测 `persistent_idempotency=true`、`platform_auto_cover=false`。只读取到女频缓存选项（更新时间 2026-12-15T17:00:49+08:00），男频无缓存未猜造。`record_publisher_validation` 对已确认字段逐项核验：阅读主题/角色/情节、内容情节/情感/人设/世界观均合法且不超上限，并为 confirmed profile 写入校验事件。至此真实 20,000 字门槛、真实 story-publish 草稿、作者补全/确认冻结、真实发布器缓存候选校验均完成；平台实时候选/真实开书仍属 P4。服务端 bootstrap 声明的自动封面仍为 false，P4 尚未改造。

## 下一步（不跳过门）

1. P4：在发布器 book_setup 中新增平台自动封面分支，保持旧本地封面路径；将 `platform_auto_cover` 能力真正改为可用后再经 P4-G 进入真实开书。
2. P5 按 WBS 执行真实平台开书/前10章/作者端正文可读验收。

### P4：进行中（`in_progress`，P4-01 真实预检达成，P4-G 未过）

- `fanqie/book_setup.py`：`BookDraft.cover_mode: "local" | "platform_auto"`，默认 `local`；auto 模式无需本地 `cover_id`，旧 local 仍强制本地封面。前端新增封面策略选择，新资料默认平台模板，auto 隐藏本地上传的必填要求；前端已重新 build 至新静态资产。
- 真实只读页面核验：平台封面弹层有「本地上传」「模板封面」两标签；模板页 45 个可见 canvas，默认第一张已选，填书名后模板实时带入书名。截图与选择证明保存于 `.local-tools/p4-*`。
- `prepare()` 自动分支：打开「选择封面」→「模板封面」→ 等 canvas → 确认默认模板 → 核验弹层关闭、封面画布回填表单、书名/标签/简介等值未变；没有调用外部生图，没有上传本地图，没有创建作品。
- **真实 `POST /api/book-setup/prepare` 成功**：job `06d2f360fb004267b88f477326ca92cd`，identifier `a48bff77d0a1d54c83a3e772f9378817`，返回 `state=AWAITING_AUTHOR, cover_mode=platform_auto, cover_status=PLATFORM_TEMPLATE_CONFIRMED, ready_to_create=true, created=false`。持久 prepared 记录 46 个 cover 画布；同请求键 `p4-real-autocover-prepare-20261222` 按 `/api/jobs/by-request` 查回同一 job。真实截图 `.local-tools/p4-real-auto-cover-handoff.png` 显示完本模式、女频、标签/主角/简介和模板封面；**未点立即创建**。
- 发布器 bootstrap 实测 `platform_auto_cover=true`、`persistent_idempotency=true`；发布器幂等定向测试 9 通过；前端 npm build 成功。服务用当前新代码在 8770 运行，专用 Chrome 9222 保持登录（账号显示笔名“泥好世界”）。
- 数据一致性：发现平台账号笔名“泥好世界”与 v1 临时笔名不一致，已走版本化修订：v2 草稿只改笔名并确认 → `release-bfd52da596b04376ad66bf3d0d978825` v2 confirmed，v1 superseded。真实 prepare 所用书名/简介/标签与 v2 一致，笔名不在平台表单字段中，封面模板由平台账号生成。
- 未完成：`ReleaseProfile → BookDraft` 的正式桥接服务/摘要绑定、同名作品/已有同作只读核对（connection 当前 books 返回空，需确认真实全量还是未刷新）、前10章计划/预检/幂等回执查询/作者端十章可读入口、P4 UI、征文活动等当前平台必填项的真实验证。**P4-G 未通过，尚未调用真实创建。**

### P4 最新真实验收进展（2026-12-22 晚）

- 新增 `pipeline/publishing.py`、迁移 `008_publisher_operations.sql`：确认资料→开书草案映射（完本模式、platform_auto、cover_id 空）、已确认笔名必须匹配平台账号、同书同资料版本持久幂等只提交一次；3 项假网关单测通过。`pipeline/publisher_http.py` 增加只读 connection。
- 平台当前登录账号“泥好世界”可见作品列表已刷新，创建前无同名作品；将笔名修订为 v2 后与账号一致。
- **真实创建成功**：使用此前真实 `book_setup/prepare` 的 identifier `a48bff…` / prepared job `06d2f360…`，创建请求持久键 `p5-real-create-new-book-20261222`，job `196f88e2e08848e8aea3ebbeaf95a66f`，state SUCCEEDED、result.state CREATED；真实作品 ID **7722022577727622168**，标题《退场之后，我重新入局》，created=true、published=false。平台没有因必填项拒绝；未使用本地封面图或外部生图。
- 创建后刷新作品列表并成功把书稿关联到该新作品；迁移 `009_platform_book_link.sql` + `PublishingBridge.sync_created_book` 从 CREATED 回执把 `platform_book_id=7722022577727622168 / platform_title / platform_book_mode=完本模式` 持久写入验收主库并记事件。未猜 ID，未写其他作品。
- **真实完本模式计划/预检通过**：只读 inspect 解析 10 章、仅 10 条非阻断 W_SHORT；真实 `/api/plan` job `bfc4052cd9364b989700c3f9c2e690f4` SUCCEEDED，web plan `506f595077f346d3bbce53750563f136`。`platform_book_mode=完本模式`、未自动切模式、请求/生效范围均 1–10、10 个 CREATE 动作、blocked=false、0 阻断、0 卷、未覆盖已有草稿；动作均为“完本模式：直接提交审核/发布，不排定时”，config publish_mode=complete、AI=false、daily_chapters=0。计划未提交任何章节。
- **仍未完成 P4-05/06/07**：正式批量提交/幂等键/响应丢失/重启重放桥接与测试、逐章回执状态投影、作者端十章正文可读入口、发布页 UI 真实计划展示、当前设置保存及 P4-G。真实开书与计划已发生（按授权的验收新作），但未发布正文；不能宣称 P4-G 或 MVP 已通过。

## 最终真实验收：MVP v4 通过（2026-12-22）

详证与边界见 [MVP_ACCEPTANCE_REPORT.md](../pipeline/MVP_ACCEPTANCE_REPORT.md)。

- 真实新作 ID `7722022577727622168`，完本模式、平台模板封面，真实创建成功并已关联主库；未本地生图、未要求先交本地封面。
- 使用平台现有 `第一卷：默认` 重新计划：web plan `7e01d12bf18e46b3b1bb2dac15a47354`，完本模式、10 CREATE、0 阻断、AI=否、不排定时。先前新建第二卷被平台“不支持多个无章节分卷”拒绝，未产生第二卷且未重试扩章。
- 真实批量 job `045432e4870c4abb9ea3e5a3dcb65c51` SUCCEEDED，批次 `d3e6820d66a246a8a056ad9a8e868e9a`，10 章逐项 DONE，0 review_failed/0 status_check_failed；作者端列表状态“待发布”（平台 SCHEDULED），未冒称已公开或签约。
- 作者端 10 个真实预览逐章核对：章号/标题正确；本地解析段落按顺序全部出现在远端正文，10/10 通过（段落 70、72、80、66、74、61、65、67、72、66）；`p5-author-readable-evidence.json` 记录 ALL_PASS=true。
- 取消/后续候选没有混入完成声明：真实市场、平台返修、自动续写、连载适配、真实图片生成替换不在本次范围。P4 批量计划/回执主要使用发布器原生工作台与本机 HTTP API，不是完整统一前端；既有发布器全量 pytest 未作通过声明。
- `pipeline/status.py` CURRENT_PHASE=`MVP_ACCEPTED`，P0–P5 complete。WBS P4-G/P5-G 已勾；最终目标只有在验收报告、实际十章可读证据、授权耗尽与无越权均确认后才标完成。

## 验收后增补（2026-12-23，不更改 12-22 真实平台验收事实）

- **工作目录创建**：新增 `pipeline/workspaces.py` 与 `POST /api/pipeline/workspaces`。前端新书表单改为“父目录（已存在绝对路径）+ 新书文件夹名”，先创建/校验空目录，再登记书；拒绝路径分隔/穿越、Windows 保留名、非空已有目录、同名文件或相对/不存在父目录。原 `POST /books` 的已存在绝对目录契约保留给直接 API/旧测试。书目录仍可自定义在任意用户选择的已有父目录下。
- **CLI 工作目录**：`ProposalService` 现在把书目录传给真实 `CodexProposalGenerator`；提案、写作/改稿、发布资料三类生成均使用书本工作目录为 cwd（日志/事件仍放项目生产 artifacts，不放书本正文目录）。
- **生成模型硬约束**：`load_codex_runtime` 改为 fail-closed：配置缺失/JSON 无效/`USE_LOCAL_CODEX` 非 false/字段不全都拒绝启动。真实 `CodexExecAdapter` 默认在 `preflight` 验证 `--ignore-user-config`、`--model`、`model_provider="novel_creator"`、wire_api/responses、requires_openai_auth=false；生产三个生成器均用此默认适配器与项目配置。写作若在队列执行前网关不合格会转 `failed`、记录 `writing.run.gateway_refused`，不会拉起 CLI。
- **隔离提案**：提案 generator 使用 artifacts 下独立 `CODEX_HOME` 与 `PYTHONDONTWRITEBYTECODE=1`，不再使用用户的官方账号登录目录。
- **前端状态文案**：更新“发布资料尚未开放”等过期文案；标明统一前端覆盖 P1–P3，P4/P5 仍走发布器原生工作台和本机 API，不虚报为一体化前端。
- **验证**：新增工作目录 4 项安全/幂等测试、工作目录 HTTP 端到端 2 项、默认严格适配器拒绝 1 项、提案 cwd/隔离环境 1 项、写作网关缺失不启动 1 项；调整运行时旧回退测试为拒绝测试。新流水线全套定向 **101 项通过**，`node --check web/pipeline_v4/app.js` 通过。未启动真实模型/平台调用做这几项测试，真实验收仍为 12-22 证据。

### 2026-12-23 第二段前端适配（过渡期两套 UI 共存）

- `PublishingBridge.publication_overview` 与 `GET /api/pipeline/books/{id}/publisher`：给新工作台投影真实发布器能力/登录状态、平台作品关联、发布资料摘要与最近操作；发布器未运行只显示不可用，不自动拉起或绕过。
- 新工作台“发布资料”页新增“本机发布器与平台作品”面板：显示在线/登录/账号、平台模板封面与持久幂等能力、已关联平台作品 ID/模式；保留“打开发布器原生工作台（过渡）”入口。
- 未创建作品的已确认资料可从新页面调用 `POST /books/{id}/publisher/prepare`：只做准备/表单/封面验证，不创建。已有关联平台作品的书拒绝再次 prepare。新 UI 仍不能创建作品、生成完本计划、批量提交或做作者端核验；这些留在旧发布器工作台，后续迁移。两套 UI 共用存储/后端，不复制书籍。
- 新增 `platform_chapters` 到 HTTP 网关操作表，为后续状态/作者端只读桥接预留；当前新 UI 未调用写发布操作。
- 新增 overview 投影测试 1 项；旧发布器进程本轮未启动。全套新流水线定向 **102 项通过**，`node --check web/pipeline_v4/app.js` 通过。真实平台状态仍以 2026-12-22 验收时记录为准；本轮没有改变平台或删除旧前端。

### 2026-12-23 启动页环境向导

- 新增 `pipeline/environment.py`、`EnvironmentService` 与 `SetupActionManager`；新增 API：`GET /setup/readiness`、`POST /setup/actions`、`GET /setup/jobs/{id}`、`POST /setup/model-config`。安装/启动接口同样走本机会话/Origin/幂等。
- 默认 Web 激活页改为“启动准备”：真实卡片显示每个外部组件状态、用途说明；区块区分核心写作（Python、Node、Codex CLI、模型网关、固定技能）与发布器/平台（相邻发布器 Python、8770、Chrome 9222、作者登录）。
- 实测本机核心 6 项就绪；8770 未运行故平台 3 项未就绪，页面按钮只提供“启动发布器工作台”“启动专用 Chrome”，不会自动安装/启动（必须用户点击）。模型表单只回显 BASEURL/模型，密码框为空；保存前验证目标配置。
- 自动任务支持 Node LTS 安装、固定版本 Codex CLI npm 安装、发布器 venv/pip 安装、启动发布器和 Chrome、检查登录；阶段进度值 2→12→(25/45/55/65)→100，失败保留错误不报成功。任务管理器测试验证幂等、后台成功进度 100；本机依赖已齐，**安装命令未在干净机器真实执行**。平台登录仍需作者本人。
- 真实隔离 UI smoke：服务 8651、独立数据库，Chrome 实测默认页标题“启动准备”、9 张状态卡、6 项 ready、两个可点击动作按钮，无页面 JS 错误；密钥输入为空。临时服务已关闭。
- 新流水线全套定向 **106 项通过**，`node --check web/pipeline_v4/app.js` 通过。模型配置测试验证留空保存旧密钥、新模型置首、未知字段保留、无效输入不写文件。

### 2026-12-23 用户手动试跑后的交互修复

- 用户停止现场：真实验收库之外的生产库（`db/pipeline.db`）中《重生了，我这次能活过五天吗》有两次并行规划（双击产生）和第 1–3 章 drafting run。已终止 Codex 子进程、笔阵 8650、发布器 8770、专用 Chrome 9222；将运行中标为 `cancelled` 并把原诊断保留到 `writing.run.cancelled` 事件；双击产生的未批准重复规划也标为取消并留原因。有效规划 run-441403… 仍 approved，原书稿/设定未删除。
- 本地文件夹选择器：`POST /workspaces/pick-directory` 由本机服务弹出系统文件夹选择框，选中只填父目录；取消/失败不改路径，仍可手填；对话框辅助进程无可见控制台。
- 统一任务控制台：底部固定可收起抽屉，每 850ms 读取真实 `events.jsonl` 的会话、模型消息、命令与退出码（敏感值脱敏，最多 120 行）；开书建议、按自然语言修订、写作规划/正文、发布资料生成共用。没有真实输出时显示等待，不编造。
- 按钮反馈/防抖：发起操作的同一瞬间禁用全部主界面按钮，`state.busy` 防重入，结束后恢复原禁用状态；先渲染再发请求，后续渲染出的按钮也受全局 busy 保护。写入后端同书 queued/running 保护（submit 与 start_drafting 双层），避免两个 Codex 终端并行。
- 自然语言修改开书建议：确认不再锁死。新增 `POST /books/{id}/proposals/revise`，作者可自由输入调整主角/核心冲突/世界规则/风格/书名等；真实模型输出完整新草稿，旧版本保留并标 superseded；新草稿重新需确认，任何已确认版本仍可继续修订。
- 运行历史与任务控制：每条显示类型、状态、开启时间、结束时间、运行 ID；running/queued 行有“终止任务”按钮并调 `POST /writing-runs/{id}/cancel`，使用适配器 `cancel_event` 终止进程树，取消结果落 `cancelled` 不伪装完成，可重新启动新任务。监控不再持有按钮锁，运行中可取消，轮询由 2.5s 缩短为 1.2s 并同步界面。
- 返回与输入：打开书后顶栏出现“← 返回书桌”；退回修改不再用浏览器 `window.prompt`，统一使用书同风格 textarea；问题回答区解释“保存草稿/确认/采纳推荐”的差异和确认后可继续修改。
- Gate 说明：截图“只有…待审可以审阅”是旧页面重复点击后的状态冲突（409），不是 Gate 判定；错误文案现说明当前状态、可能已处理、请刷新不要重复点击。真实 `check_failed` 页面解释 Gate 是章节齐全/非空/追踪哈希/范围的确定性核验，不进入待审也不自动继续。取消的正文运行原错误来自 Codex 试图在同一 shell 里 init 后 `Remove-Item` 临时文件被策略拒绝，已保留诊断；该次未写完整三章，不计通过。
- 自动启动发布器/Chrome 的辅助子进程改为 `CREATE_NO_WINDOW`/无窗口标志，不再弹出额外 Python 控制台；专用 Chrome GUI 仍按用户操作显示用于登录。
- 验证：新流水线定向 **116 项通过**，`node --check` 通过；真实 Chrome 烟雾检查确认确认后修订输入框、返回书桌、3 条运行历史、最新已取消状态与简洁错误、控制台日志 API 返回真实事件。临时 8652 服务已关；8650/8770/9222 均未重启。

### 2026-12-23 继续融合发布与现状分析

- `PublishingBridge` 增加新工作台可直接调用的创建作品、完本前10章计划、批次提交方法，继续把持久键/任务/回执记入 `publisher_operations`，并以明确 CREATED 回执关联平台作品。新 UI 发布资料页提供对应按钮/确认文字/计划摘要/逐章回执；仍然通过本机旧发布器执行，不直接自动化平台。假网关完整流程测试通过（prepare→create→plan→batch），**新入口尚未做真实平台动作**。
- 现状分析来源定位：仓库里没有名为“现状分析”的模块，现有可用数据是 `E:\novels\平台雷达` 的市场报告。新增只读 `ReportMarketContextProvider`，默认取最新 `番茄长篇市场风向报告_*.md` 的“扫榜结论/现状”段，带标题、报告期、路径、SHA-256、修改时间、摘录截断标记。旧市场模块/采集器未改。
- 开书建议页新增“现状分析参考（可选）”：展示来源与摘要，勾选后生成建议；`ProposalService.generate/answer/confirm/revise` 与写作任务包均保留同一引用及原文摘录；不勾选保持 `market_intel_ref=null`。提示词明确约束单期现状不能改写为涨跌趋势或保证爆款。未真实调用模型验证该模式。
- 全量定向测试 **120 项通过**，`node --check` 通过。没有启动真实模型/平台或遗留后台任务。
- 2026-12-23 晚隔离 UI smoke（生产库副本+临时 8652，已关闭）：新书无开书建议时真实显示“现状分析参考（可选）”，最新报告为 `番茄长篇市场风向报告_2026-12.md`（按 mtime 选，2026-12-22T13:19:45，SHA `3bb07e087802…`），展开摘录 6821 字且保留“单期现状不能宣称涨跌”限制；勾选框可用。旧书的发布资料页在发布器离线时显示真实“未运行”和准备按钮入口，无 JS 错误。未点击任何生成/安装/发布按钮。
- 2026-12-23 晚 smoke 补修：发布资料页现在进入即渲染“本机发布器与平台作品”面板（先显示读取中/离线状态，再异步填入真实连接）；确认发布器离线文案可见、无未处理 JS 异常。临时 8652 服务已关闭，所有服务仍保持停止。新增/调整测试后 `market_context` 与 `publishing` 8 项重跑通过，前端语法通过。

### 2026-12-23 新工作台作者端正文核验

- 新增 `pipeline/author_verify.py` 与 `scripts/author_preview_verify.py`：仅在发布器已连接且作者已登录时，先只读读取平台章节列表，再用发布器已有 venv/Playwright 连接专用 Chrome，逐章打开作者端预览，核对章号、标题、本地段落按顺序匹配；结果保存到 `publisher_operations`（operation=`author_verify`），包含 10 章摘要和截图路径。
- 新发布页在平台作品存在且发布器在线时显示“核验作者端前 10 章正文（只读）”按钮与逐章结果；不再只有旧工作台入口。它只读、不提交、不登录，缺登录/缺章/子进程失败时显示未通过而非假通过。
- 新增 2 项隔离测试通过（包括重放不重复任务）；全套新流水线定向 **122 项通过**，`node --check` 通过。
- **真实只读核验成功（2026-12-23 晚）**：在验收库副本（`.local-tools/unified-author-verify-smoke.db`）、临时 8652、发布器 8770 和专用 Chrome 上调用新端点 `POST /books/{id}/publisher/verify-author`，返回 HTTP 200、operation `pubop-4a343e36f2b64fe79ac623639b9af8b9`、state SUCCEEDED、ok=true、10 章逐章均可读。段落匹配数 70/72/80/66/74/61/65/67/72/66 与 12-22 人工核验一致，截图保存于 `.local-tools/pipeline-artifacts/publishing/author-verify/<op>/author-preview-chapter-001.png`。过程只 GET 作者端预览，没有平台写动作；验证后已关闭临时 8652、8770、9222。生产验收库未改，使用副本。
- **真实现状参考生成质量修正（2026-12-23 晚）**：隔离临时库+真实 Codex 首次带报告生成虽结构合法，但 `assumptions` 仍写“不引用市场情报”，定位到旧前提与新参考段冲突。已改为有参考时只允许使用所提供可追溯报告摘录、禁止另联网/虚构，并要求在 `idea_summary` 或至少一个推荐方向说明所用信号；无参考仍保持原禁引边界。修复后真实生成 v2 成功：`proposal-cd391ea4c6cc4b6cbb55bbbd22c017b7`，`idea_summary` 明确引用《番茄长篇市场风向报告_2026-12》、2026-12 报告期、报告指标与“不承诺涨跌/爆款”限制，并结合作者想法提出品牌策略职场方向；`market_intel_ref.sha256=3bb07e…`。证据 `.local-tools/market-reference-real-20261223/`，仅临时库，不触碰生产书/平台。第一次失败模式作为提示词冲突修复依据保留，不用于质量通过声明。
- 新增 HTTP 接线测试：新 UI 对应的 prepare/create/plan/batch/verify-author 路由真实抵达桥接并校验参数（1 项）；全套定向现为 **123 项通过**。真实创建/计划/批次写流程仍待用户复测，未因假网关路由测试而标通过。

### 2026-12-23 模块拆卸：调查/写作/发布

- 迁移 `010_book_publish_enabled.sql`：`books.publish_enabled`（旧书默认 1，保留已验收作品）。新书 API 只有显式 `publish_enabled=true` 才启用发布；新 UI 登记表单默认“仅写作”。`POST /books/{id}/delivery` 可在尚无平台作品时切换，平台作品已建后禁止伪关闭。
- 仅写作保护：`ReleaseProfileService` 的生成/重解析/编辑/修订/确认/候选校验入口和 `PublishingBridge.prepare_book` / `sync_created_book` 均校验开关；新 UI 的发布资料页在仅写作时隐藏发布表单，只提供“启用发布模块（仍不自动发布）”。写作/审阅/规划/十章停点完全不受影响。
- **写作 Gate 脱离发布器**：`writing-gate@3` + `LocalManuscriptFacts` 从书目录 Markdown/标题/段落与固定技能 `tracking_commit.js` 核验；`project_writing_gate` 不再寻找 `fanqie-auto-publish` 或其 venv。发布器的原解析器桥仍独立存在供发布阶段使用。真实已验收十章用本地 facts 只读重读：10 章，段落数 70/72/80/66/74/61/65/67/72/66，哈希前 8 位与验收时一致；未改变已批准运行或 Gate 历史。测试用无效发布器路径构造 Gate 仍成功。
- **启动页模块边界**：增加三个卡片：调查“未安装（独立后置）”、写作“核心模块，可用时提示不依赖调查/发布器”、发布“按书可选，默认仅写作，环境未就绪不影响写作”。就绪判定拆开：写作只要求 Python/Node/Codex/模型/固定技能；发布器 Python、8770、Chrome、登录仅归发布。
- **未做到**：没有独立调查模块可安装；没有完整插件注册/卸载系统；没有“禁用写作模块后直接对任意外部稿件发布”的独立发布产品。不会把这些写成已完成。
- **验证**：新增/调整独立 Gate、真实十章本地 facts 兼容、发布开关默认/后端拒绝/启用后不可撤回、启动页模块卡片相关测试；整套定向 **110 项通过**，`node --check web/pipeline_v4/app.js` 通过。未启动真实模型/平台动作。

### 2026-12-25 本地 MVP 缺口补齐（版本化编辑、返修、双轨审稿、监督续写、发布工作台融合、观测）

本轮按 [LOCAL_MVP_GAP_PLAN.md](LOCAL_MVP_GAP_PLAN.md) 实现本地缺口；不改变 2026-12-22 真实平台验收事实，不启用公网/远程，不修改 `market/` 或 `vendor/`。

| 模块 | 实现位置 | 证据 |
|---|---|---|
| 版本化设定/大纲/人物卡 | `pipeline/documents.py`、迁移 `013_document_versions.sql` | 20 项单测：初始版本、保存/恢复不可变版本、历史、diff、`expected_sha256` 冲突、路径/符号链接/NTFS junction/大小拒绝、影响提示、bundle 摘要、运行后捕获变化、书锁保护、相同内容不新增版本、命令结果不重复存正文 |
| 书级锁 | `pipeline/book_locks.py`、迁移 `014_review_control.sql` | 11 项单测：同书互斥、不同书并行、过期回收、心跳、owner 校验、幂等释放 |
| 已批准批次返修 | `pipeline/writing.py` `request_revision`、`review`、`continue_next` | 写作 28 项单测（含返修、旧审阅失效、锁冲突、执行早失败/最终更新失败释放锁、输出摘要缺失 fail-closed、返修 supersede 防覆盖、监督有界续批）；返修批准后原批次 `superseded_by_run_id`，发布资料门槛排除 |
| 全局审稿 | `pipeline/global_review.py`、`pipeline/schemas/global_review.schema.json` | 17 项单测：只读整书审稿、问题清单校验、锁冲突、取消、不同书并行、问题转局部返修、执行时锁归属校验/过期重取、start 失败不留下无锁 queued run |
| 监督自动续写 | `pipeline/supervisor.py` | 20 项单测：预算、暂停/恢复/取消、退避、连续失败停止、不自动批准、同书单 active 会话、两步幂等重试对账；服务端后台 tick 只排队并提交执行 |
| 发布工作台融合 | `pipeline/publisher_setup.py`、`pipeline/environment.py`、`pipeline/publishing.py` | 发布器安装/运行 + 环境共 57 项单测 + 7 项发布桥接单测：状态机、安全下载、单实例、停止前 PID 身份校验、自定义端口健康检查、失败清理 junction、当前书隔离 workspace、共享契约脱敏 |
| 环境并行任务 | `pipeline/environment.py` | 不同资源组并行、同资源冲突、每任务独立进度/取消/日志；57 项发布器/环境单测 |
| 结构化日志/性能 | `pipeline/observability.py`、迁移 `015_observability.sql`、`pipeline/metrics.py`、`pipeline/server.py` | 观测/服务端/指标/远程共 51 项单测；HTTP/写作/Gate/提案/发布资料/发布器/环境/全局审稿/监督/文档保存检测点；`GET /logs` 过滤、`/metrics` 新聚合；camelCase/Bearer/赋值式脱敏；性能表保留上限/过期清理；setup jobs 快照加锁 |
| 服务端/UI 接入 | `pipeline/server.py`、`web/pipeline_v4/` | 新增文档、返修、全局审稿、监督、发布器安装/共享、日志路由；新 UI 视图与并行进度条；`node --check` 通过；隔离临时库 + 无头 Chrome 烟雾覆盖 7 个视图（含文档保存），无 JS 错误 |

**验证命令与结果：**

```powershell
python -m unittest tests.test_pipeline_skills tests.test_pipeline_codex_adapter tests.test_pipeline_runtime tests.test_pipeline_store tests.test_pipeline_publisher_gateway tests.test_pipeline_proposals tests.test_pipeline_release_profiles tests.test_pipeline_writing tests.test_pipeline_gates tests.test_pipeline_publisher_facts tests.test_pipeline_publishing tests.test_pipeline_author_verify tests.test_pipeline_workspaces tests.test_pipeline_environment tests.test_pipeline_console tests.test_pipeline_market_context tests.test_pipeline_metrics tests.test_pipeline_workspace_integrity tests.test_pipeline_remote_access tests.test_pipeline_server tests.test_pipeline_server_p1 tests.test_pipeline_server_p2 tests.test_pipeline_server_publishing tests.test_pipeline_documents tests.test_pipeline_book_locks tests.test_pipeline_observability tests.test_pipeline_publisher_setup tests.test_pipeline_global_review tests.test_pipeline_supervisor tests.test_pipeline_local_integration tests.test_pipeline_performance_smoke -q
# Ran 302 tests in 167.699s — OK

node --check web/pipeline_v4/app.js
# exit 0
```

**边界与未完成：**

- 真实平台端到端复验未做：新 UI 的创建/计划/批次/作者端核验仍需作者本人登录后复验；本轮未触发真实平台写动作，也未启动真实 Codex 生成。
- 发布器下载/安装/启动按钮已用假实现与隔离测试覆盖，未在缺依赖的干净机器上真实下载安装。
- 公网/远程 8651、Cloudflare、OS 级沙箱、审批 agent 按后置 PRD 保持未启用；完整插件化、独立调查模块仍后置；旧市场工作台已原生融合到新 UI。
- 旧发布器原生工作台保留共存；两套 UI 共用同一后端与持久幂等，不各建一份书。
- 本机 8650 已重启加载新代码；生产 `db/pipeline.db` 从 schema 12 迁移到 15，再迁移到 16（备份 `.local-tools/pipeline-before-20261225.db`、`.local-tools/pipeline-before-20261228.db`），迁移后 2 本书保留、无活动写作运行/书锁/监督会话；`/health` 返回 schema 16，首页已包含“设定与大纲”“装配发布工作台”和原生市场工作台入口。
- 独立审查后的安全加固：拒绝 NTFS junction 逃逸；文档保存/恢复受书锁保护；全局审稿执行时校验锁归属；写作执行早失败/最终更新失败释放锁；输出摘要缺失时审阅 fail-closed；返修 supersede 防覆盖；发布器停止前校验 PID 身份；监督两步幂等对账与同书单 active 会话；远程 guest 不再能读 `setup/readiness` 或 `/locks`；日志脱敏覆盖 camelCase/Bearer/赋值式；性能表保留上限与过期清理。

### 2026-12-25 文档与冗余审计

- 新增文档总入口 [docs/README.md](../README.md)、当前架构 [ARCHITECTURE.md](ARCHITECTURE.md)、运行手册 [RUNBOOK.md](RUNBOOK.md)、测试说明 [TESTING.md](TESTING.md)、本地 API 索引 [API_REFERENCE.md](API_REFERENCE.md)。
- 更新过期口径：`AGENTS.md` 的十章硬上限说明、`ARCHITECTURE.md` 的旧 M0 状态提示、审阅双轨/二次审阅/发布工作台 PRD 的“未实现”状态、`PUBLIC_ACCESS_SECURITY.md` 的性能面板状态、`WBS_MVP.md` 的迭代索引、`MANUAL_RETEST_CHECKLIST.md` 的新模块复测项。
- 文档相对链接检查：0 个失效链接。
- 冗余审计：未发现需要删除的重复源码；重复内容集中在不可改的 `vendor/oh-story-personal-dev/` 固定技能快照（保留）；历史截图/演示资料保留为验收证据；仅清理本轮临时 UI 烟雾脚本/临时库/截图（`.local-tools/ui_smoke*.py`、`.local-tools/ui-smoke*`）。
- Handoff 复核：已在 [HANDOFF_2026-12-25.md](HANDOFF_2026-12-25.md) 第 10 节逐项对照；本地可开发缺口已覆盖；旧市场完整 UI 已于 2026-12-28 原生融合；公网/远程、真实平台 E2E、干净机器安装等仍未覆盖并明确标注。

### 2026-12-28 发布工作台装配开关与原生市场工作台

- **发布工作台装配开关**：新增 `app_settings` 表与 `pipeline/settings.py`；`publisher_enabled` 默认 false。启动准备页新增滑动开关“装配发布工作台”：关闭时一键启动只处理写作环境，跳过发布器/Chrome/作者端登录；打开后一键启动按顺序检查发布器仓库 → Python 环境 → 发布器服务（需先选当前书）→ 专用 Chrome → 作者端登录。打开时若已选当前书会立即启动发布器；关闭时若存在进行中的平台任务会拒绝停止。
- **作者端环境检查**：新增“检查作者端环境”按钮，只检查登录状态，不自动登录/处理验证码；一键启动在发布工作台已装配且已选当前书时也会检查作者端登录。
- **原生市场工作台**：新增 `pipeline/market_workbench.py`、迁移 `016_market_workbench.sql` 的 `market_jobs` 表；新 UI 市场页改为原生“市场风向/平台雷达”双标签，支持报告浏览、Markdown、生成记录、生成任务、进度/阶段/事件、取消、资源检查、profile/采集模式/并行数/分析档位。新 UI 不再调用 8642 旧服务；旧 runner 只读复用，不修改 `market/`/`worker/`。
- **性能**：readiness 组件检查增加短 TTL 缓存（Node/Codex/技能/发布器环境 30s、发布器仓库 5s、平台探测 1s），setup 动作完成后失效缓存；避免每次打开页面都重复跑 15s 发布器依赖导入检查。
- **测试**：新增 `tests/test_pipeline_market_workbench.py`、`tests/test_pipeline_settings.py` 及服务端/远程路由测试；全量新流水线定向 **351 项通过**；`node --check web/pipeline_v4/app.js` 通过；隔离临时库 + 无头 Chrome 烟雾覆盖装配开关、一键启动跳过/提示、原生市场双标签、发布页未装配提示，无 JS 错误。
- **未做**：真实平台端到端复验、干净机器真实下载/安装、公网/远程/审批 agent、完整插件化、独立调查模块仍后置；旧 8642 入口保留但新 UI 不依赖。
- **生产状态**：8650 已重启加载新代码，schema 16；`publisher_enabled=false`（默认未装配），发布器未运行；原生市场工作台读取到 4 份市场风向报告、5 份平台雷达报告。

### 2026-12-28 启动准备双栏与 AI 最终回复

- **启动准备双栏**：环境卡片改为“已完成环境 / 未完成环境”两栏。已完成环境默认只显示前 2 项，其余折叠，可“展开其余 N 项 / 收起其余项”；未完成环境默认全部展开。发布工作台未装配时只展示核心写作环境，并在左栏显示“发布工作台未装配”说明；装配后展示发布器/平台环境。
- **AI 最终回复**：新增 `GET /api/pipeline/writing-runs/{id}/final-message`，只返回 `{run_id, available, message}`；创作页新增“AI 恢复”按钮和运行历史行内“AI 最终回复”按钮，打开专用对话框，正文只显示 AI 最终返回消息（不显示运行 ID、时间、路径、tokens 或错误元数据）；无消息时显示“该运行没有可恢复的 AI 最终回复。”。
- **测试**：新增 final-message 路由测试；全量新流水线定向 **355 项通过**；`node --check` 通过；隔离临时库 + 无头 Chrome 烟雾验证已完成默认 2 项/展开/收起、未完成全部展开、AI 对话框消息精确匹配且不含运行 ID，无 JS 错误。
- **生产状态**：8650 已再次重启加载双栏与 AI 对话框；`/writing-runs/{id}/final-message` 对已批准运行返回 `available=true`，首页包含 `setup-done-column` 与 `ai-final-dialog`。

### 2026-12-28 交互细化：控制侧开关、吸顶跳转、审稿双栏、市场合并、导航红点、终止确认

- **发布工作台滑钮改为纯控制侧**：点击滑钮只保存 `publisher_enabled` 并更新本地 UI，不再触发 readiness/settings 检查、不启动发布器、不跟踪环境任务；检查/启动后置到“一键启动缺失环境”或“检查作者端环境”。
- **开书建议吸顶跳转**：确认后的开书建议页顶部新增吸顶操作条，提供“进入创作并启动开书规划 / 先进入创作页”；若该书已有该简报的规划运行，顶部和底部都隐藏启动按钮，只保留“先进入创作页”和“不要重复启动”提示。
- **审稿双栏**：审稿页改为左侧审查项列表 + 右侧整体卡片；未选中时右栏只显示“请点击左侧具体审查项，以查看写手的最终总结”；选中后显示写手最终总结（只读，来自已有 final-message）和原审稿工作台。左侧列表始终可见并高亮当前项。
- **移除顶部“AI 恢复”按钮**：保留运行历史行内“AI 最终回复”按钮和 AI 最终回复对话框；修正“恢复/回复”错别字。
- **发布资料间距**：统一 `#release-workbench`、`#release-form-panel`、面板/操作行/表单字段间距，并自查其他页面。
- **市场入口合并**：移除“市场风向/平台雷达”两个标签页；市场页只保留一个入口、一个合并报告列表（带类型徽标）和一个“报告类型”参数选择；生成/进度/取消/日志/资源检查仍支持两类报告。
- **导航红点**：启动准备、市场风向、创作、审稿、发布资料导航项在对应模块有活动任务时显示红点；每 1.5s 更新。
- **终止任务二次确认**：底部模拟终端“终止任务”先弹出“确认终止任务”对话框，确认后才调用取消接口；取消/失败时恢复按钮。
- **写手最终总结提示词调查（未改提示词）**：固定技能 `story-long-write/SKILL.md` 已有“面向作者的汇报”，`flow-drafting.md`、`flow-outline.md`、`flow-revision.md` 有“向作者汇报”；`pipeline/writing.py` 要求最终回复为 JSON 结果信封，`task_envelope.schema.json` 强制 `summary` 非空（1–4000 字）。因此写手提示词已有总结要求，本轮未新增/修改提示词；审稿右栏只展示已有 final message。
- **状态机文档**：新增 [STATE_MACHINE.md](STATE_MACHINE.md)，用 Mermaid 表述主流程、写作运行、发布资料、全局审稿、监督续写、市场任务、书级锁、发布器操作。
- **README 主流程图**：README 顶部加入一张竖向 `flowchart TD` 主流程（创作 + 发布），并链接到完整状态机文档。
- **验证**：`node --check web/pipeline_v4/app.js` 通过；隔离临时库 + 无头 Chrome 烟雾验证滑钮只发 settings 请求、吸顶按钮/重复启动保护、审稿双栏占位与最终总结、无“AI 恢复”、导航红点、终止确认、市场合并 9 份报告/9 个类型徽标、发布间距 16/14px，无 JS 错误。后端全量 355 项测试保持通过（本轮仅改 UI/文档）。

### 2026-12-29 交互修复与拆书/全文适配设计

- **吸顶条颜色**：开书建议吸顶操作条改为浅绿底 `#e7f0e8` + 深松绿边框 `#2f5d50`，与米色页面明显区分。
- **二次修改原文**：`review-bundle` 在当前 `正文/` 缺少目标章时回退到该运行快照（优先 `after-writing:<run_id>`，否则运行前最近快照），并给 `drafting`/`revision` 都生成前后 diff。生产 `run-750744…`（第10章）当前正文缺失，已从快照返回 `正文/第010章_钱买的是名字.md`（`from_snapshot=true`，2833 字）。
- **继续创作入口**：当最新运行是 cancelled/failed/interrupted/blocked/check_failed，但存在更早的已批准正文/返修批次且无活动运行时，创作页显示“继续生成第 N+1..N+3 章”，基于最近已批准批次继续；不重启失败任务。监督自动续写面板改为默认折叠的 `<details>`，降低页面复杂度。
- **无思路/无书名建书**：书名可留空，后端用文件夹名作为工作书名；开书建议的作者想法可留空，提示词使用“作者尚未提供任何创作想法或书名”的占位说明，仍要求输出完整 schema；不改变输出契约。
- **设计草案**：新增 [DECONSTRUCTION_AND_FULLTEXT_ADAPTATION_PLAN.md](DECONSTRUCTION_AND_FULLTEXT_ADAPTATION_PLAN.md)，覆盖拆书/导入（`story-import`/`story-long-analyze`、TomatoNovelDownloader 手动导入、长任务保活/预算/续跑）、设定修改后的 `needs_review` 一轮复核、发布资料改名/主题变更后的全文适配。**仅为设计，未改状态机/未实现拆书长任务。**
- **验证**：全量新流水线定向 **361 项通过**；`node --check` 通过；隔离临时库 + 无头 Chrome 烟雾验证吸顶条颜色、取消后继续按钮、监督面板折叠、无“AI 恢复”、无书名/无想法占位、审稿快照回退原文，无 JS 错误。
- **生产状态**：8650 已重启加载新代码；`run-750744…` 的 review-bundle 已返回快照中的第10章原文。

### 2026-12-30 书名/文件夹重命名

- **后端**：新增 `pipeline/book_admin.py` 的 `BookAdminService.rename` 与 `POST /api/pipeline/books/{id}/rename`。书名随时可改（只改本地 `books.title`，不改 `platform_title`）；文件夹重命名仅在未创建平台作品、无活动/待审写作任务、无书锁、无活动全局审稿/监督会话、无活动发布器操作、目标目录不存在且名称合法时允许。
- **路径同步**：移动目录后更新 `books.directory`、`release_profiles.file_path`、`publisher_operations.request_json/result_json/prepared_job` 中旧目录路径；数据库更新失败时回滚目录移动；写 `book.renamed` 事件；命令幂等。
- **UI**：书桌卡片改为可键盘打开的 `<article>`，新增“编辑”按钮与“编辑书名 / 重命名文件夹”对话框；平台作品已建或目录缺失时禁用文件夹输入并提示；保存后刷新书桌/当前书详情。
- **验证**：全量新流水线定向 **384 项通过**；`node --check` 通过；隔离临时库 + 无头 Chrome 烟雾验证书名+文件夹重命名、卡片刷新、`release_profiles.file_path` 同步、平台作品仅改书名、无 JS 错误。
- **生产状态**：8650 已重启加载重命名接口与 UI；schema 16；未自动重命名任何现有书（`test1` 仍保持原名，等待作者在书桌点“编辑”）。

### 2026-12-30 公网朋友访问 PRD 草案

- 新增 [PRD_PUBLIC_FRIEND_ACCESS.md](../pipeline/PRD_PUBLIC_FRIEND_ACCESS.md)：仅 `E:\novels\remote`、固定 `remote-test1.hunaochufang.xyz`、复用现有 Named Tunnel、执行前无工具 LLM 审批；作者已确认不做 OS 隔离、同用户运行并接受残余风险；Guest 允许设定/大纲编辑与导出，市场/导入拆书暂不开放。
- v0.3 评审修订已确认远程模型并发上限为 2、审批不限次数，导出仅含设定、大纲和正文。对照源码补充了 Guest 身份与同源检查、目录与字段权限、审批防重、停用恢复和分阶段验收条件。
- 评审阶段只核对文档与源码。后续首版开发进展如下。

### 2026-12-30 公网朋友访问首版开发，未上线

- 远程专用入口 `pipeline.remote_server` 和 `web/guest/`，固定 8651 回环。验证 Access JWT、Host、写入 Origin、主体会话与幂等键，单库绑定受邀成员集合，分离书稿和私有区。旧远程模式转入同一服务。新增远程表只在远程库初始化，作者库不升级。
- 提案与写作共用两执行名额。无工具网关审批不限次数，绑定输入版本，意图落盘后才启动 Codex。支持取消、异常重启防重、人工核对和停用。已接入提案、手动分批、文档版本、重新核验、审阅改稿和限定目录 ZIP。
- [运行与验收说明](GUEST_RUNBOOK.md)列出独立环境、参数、身份配置、资源默认值和限制。本机已安装隔离的 JWT 依赖且依赖一致性检查通过。初版编码阶段未创建远程书稿，后续身份及模型配置见下文。
- 静态检查通过 Python 编译、前端 JS 语法及远程模块 Ruff。全部涉及的 Python 文件仍有 64 项旧告警，按文件和规则消息对比 HEAD 无新增。已写隔离测试和[审批样本](../../tests/fixtures/guest_approval_cases.json)，按作者手测约定未执行。G1–G6 尚未验收。未启动服务、修改隧道、调用真实模型或执行平台动作。

### 2026-12-30 双人共享书桌与本机配置，实例保持停用

- 两个指定邮箱共用同一远程库、同书锁和两个模型名额。写会话、请求去重、审批绑定和操作记录按成员区分。每个邮箱独立绑定 Access 主体，保留旧单邮箱库的归属检查。修正首次建立远程库时归属记录的插入列数。
- 已在仓库外的远程私有目录配置两个邮箱、签发者和受众。按作者确认复用现有 DS4.1 网关与密钥，核对两份配置的有效模型、参数和密钥一致。收紧私有目录权限，未修改作者原配置。
- 未登录访问朋友域名收到 Access 登录跳转，团队域名和应用受众匹配。未修改隧道或其他域名，未验证回源、白名单登录、模型调用或真实书稿操作。未启动 8651，未创建远程数据库。
- 新增成员归属、会话隔离、幂等、交叉编辑、冲突与 ZIP 下载用例，按作者手测约定未运行。远程模块和新增测试文件 Ruff 通过，既有服务测试文件仍有一项原有 RUF059。Python 编译与前端 JS 语法检查通过。

### 2026-12-31 朋友工作台已开启

- 已按作者要求启用两人共享书桌并后台启动 `127.0.0.1:8651`，未设开机自启。项目内原虚拟环境受 Windows 低完整性限制，现使用 `E:\novels\remote\.guest-venv`。依赖检查通过，私有库已初始化。启动和停用见[运行说明](GUEST_RUNBOOK.md)。
- 首页和 bootstrap 在未登录时，本机返回 401，公网返回 302 并跳往匹配团队及应用的 Access 登录页。未验证登录后的隧道回源、受邀成员操作及模型生成。未调整现有隧道和其他服务。

### 2026-12-31 修复朋友书桌登录失败首页

- 首页验证失败返回带重试和手动重新登录操作的 HTML，接口保持 JSON。退出链接固定返回书桌，提示同一 Access 团队其他应用的会话影响。公钥获取失败提示稍后重试，启动时预取公钥。书桌会话变化后可保留输入并恢复，不自动重发操作。
- 经作者确认单独重启 8651，未变更其他服务。实际只读检查证实本机无令牌首页返回 401 HTML，bootstrap 返回 401 JSON，公网无会话时两者均跳转至匹配的 Access 应用。首次失败的确切原因没有历史诊断，登录后工作台待验收。
- 远程模块 Ruff、Python 编译、前端 JS 语法检查通过。新增恢复页和公钥异常用例未执行，既有服务测试文件仍保留一项原有 RUF059。

### 2026-12-31 Cloudflare Access 统一管理共享书桌成员

- 旧实例重复检查固定邮箱名单，导致通过应用验签的登录请求仍被拒绝。按作者确认切换为 Cloudflare 应用准入，保留已移除邮箱的本机拒绝规则。所有获准成员共用书稿和两个模型名额。会话、操作记录与请求去重按身份区分。私有配置不进仓库。
- 停止 8651 前后均确认原库没有成员绑定、书稿、任务或请求。备份并核对数据库和访问配置后，只调整该空库的归属标识。旧固定成员模式仍可用，已有书稿的库不自动转交。只重启了朋友实例。
- 本机无凭据首页及初始化接口返回 401，公网无会话返回匹配的 Access 302。11:29:28 首次收到已认证的书桌初始化请求。多人交叉编辑、下载和拒绝名单真实登录尚未实测。已补充准入、拒绝和会话隔离用例，按手测约定未运行。远程模块 Ruff、Python 编译和前端 JS 语法通过，既有服务测试文件仍有原有 RUF059。

### 2026-12-31 共享书桌交互和开书保存

- 朋友端复用原工作台样式、导航、作品选择器与任务控制台，恢复 GitHub 仓库并加入 Issue 入口。CLI 仅返回任务事件摘要和统计。性能页包含首事件、用量、耗时与审批情况，旧任务不补造指标。开书建议支持选段手改另存、引用后要求模型修订。设定与大纲用分组目录和右侧编辑区。
- 合并初始化请求，缓存空闲作品与版本化文档，合并重复读取，运行时只轮询进度。创建时保存书名和想法，后续草稿自动保存，提案和回答同步到书目录的 `开书信息.json`。保存与读取规则见[朋友访问 PRD](../pipeline/PRD_PUBLIC_FRIEND_ACCESS.md)和[运行手册](GUEST_RUNBOOK.md)。
- 按授权确认空闲，备份远程数据库和原静态文件，仅重启 8651。核对两本作品补齐的开书信息与库中第 3 版、第 1 版相符，原等待回答的规划未重放。数据库快速检查通过。本机未认证首页与初始化请求返回 401，公网无会话均返回匹配应用的 Access 302。没有改隧道或调用真实模型。
- 远程模块与朋友端测试文件 Ruff、Python 编译、JS 语法及差异空白检查通过。`tests/test_pipeline_server.py` 第 256 行仍有既存 RUF059 告警。已补用例，按手测约定未运行。登录后选文、任务实时显示、两人协同与公网性能仍待使用者验收。

### 2026-12-31 朋友书桌 Markdown 预览

- 设定、大纲和批次审阅中的 Markdown 文件默认排版阅读。沿用工作台的 `md-view` 样式，支持标题、列表、表格、强调、引用和代码，隐藏正文中的内部定位注释。用固定 DOM 元素和文本节点呈现，不执行文档中的 HTML，不加载远程资源。
- 编辑和预览共用现有源码，切换保留草稿。保存、恢复、检查影响和版本差异接口未变。改动只涉及静态资源与文档，未重启服务或写入书稿。登录后的布局及编辑流程待手测。

### 2026-12-31 远程运行文档与仓库说明

- README 按本机作者与受邀成员区分使用流程，旧演示移到折叠区。[远程启动与参数手册](GUEST_RUNBOOK.md)集中说明首次配置、两种启动方式、命令与兼容参数、停用标记、登录排障和待核对任务处理。
- 更新文档索引、本机运行手册、架构、API、测试和主 PRD 对朋友书桌的说明。文档整理不变更运行配置、隧道或成员权限。
