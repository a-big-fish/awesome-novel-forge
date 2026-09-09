# 笔阵 · 多 Agent 小说工场 —— 项目架构

> 版本 v1.0(2026-09-09)。状态:待确认。
> 一句话:用「配置驱动的状态机 + codex exec 无头会话 + SQLite 状态库」编排七个角色,把长篇小说生产拆成可观测、可审批、可回滚的流水线。

## 0. 总览

```
┌────────────────────────────────────────────────────────────────┐
│                          仪表盘 (Web)                           │
│   仪表盘 / 市场风向 / 开书 / 工作进程 / 审批                      │
└──────────────▲─────────────────────────────────────────────────┘
               │ REST + SSE
┌──────────────┴──────────────┐    subprocess JSONL    ┌──────────────────┐
│   orchestrator (FastAPI)    │───────────────────────►│ codex exec 会话池  │
│   - 任务/API/审批/SSE        │◄───────────────────────│ (每角色独立会话)    │
└──────────────┬──────────────┘   事件流落库            └──────────────────┘
               │ 读/写                        ▲ AGENTS.md 人格 + sandbox 按角色收紧
┌──────────────▼──────────────┐               │
│   SQLite (唯一事实来源)       │        ┌──────┴──────┐
│   books/workflows/tasks/     │        │ 作品工作区    │
│   events/feedbacks/          │        │ E:\novels\   │
│   approvals/costs            │        │ canon/ 等     │
└─────────────────────────────┘        └─────────────┘
```

三条铁律:
1. **编排器零智能**:只做状态流转、进程管理、事件落库。所有"聪明"都在 Agent 的提示词里。
2. **数据库是唯一事实来源**:进程可死可重启,状态不丢;会话上下文活在 Codex 会话文件里,库中只存指针。
3. **Agent 互不直连**:一切协作通过 文件系统(canon/manuscripts/reviews)+ 数据库 传递。

## 1. 角色清单(七个,配置即人格)

| 角色 | 职责 | 会话策略 | sandbox | 写权限 |
|---|---|---|---|---|
| researcher 调研员 | 抓番茄榜单/词云 → 风向报告 → 选书清单 | 每次新会话 | **放宽(需联网)** | reports/ |
| analyst 拆书员 | epub → 世界观/角色/节奏/爽点 融合档案 | 每本书新会话 | workspace-write | canon/fusion/ |
| author 作者 | 章节写作、按反馈修订、整卷优化、canon 维护 | 批内复用会话,跨批新会话+摘要层 | workspace-write | manuscripts/ canon/ |
| reader-m ×N | 男频视角初读,输出评分+意见 JSON | **永远新会话**,不读大纲 | read-only | reviews/ |
| reader-f ×N | 女频视角初读,同上 | 同上 | read-only | reviews/ |
| reviewer 审稿人 | 连续性/伏笔台账核对,红牌否决制 | 每批新会话 | read-only | reviews/ |
| archivist 归档员 | 章节摘要、canon 版本化、git commit | 小任务新会话 | workspace-write | canon/ summaries/ git |

要点:
- 读者/审稿人**机械性失忆**:永不 resume,每次全新会话读稿,保证"初读体验"。
- 读者不读大纲和伏笔台账(信息不对称是角色扮演的一部分);审稿人全读。
- reviewer 输出固定 JSON:`{verdict: pass|red_card, issues:[{type, chapter, quote, fix_hint}], score}`。红牌 = 连续性错误/伏笔漏回收,强制转人工。
- reader 输出固定 JSON:`{score: 0-10, abandon_risk: low|mid|high, comments:[{quote, note}], tags}`。评分喂仪表盘趋势图。

## 2. 三条工作流(状态机)

工作流的**拓扑写死在代码里,参数全部来自 book.yaml**。三种 workflow 类型:

### 2.1 workflow: research(调研,开书前)
```
research → report(落 reports/) → 选书清单 → [人工门①: 人工搜索+下载 epub 入书源库]
        → 拆书 fanout(每本 epub 一个 analyst 任务,可并行) → 融合档案 → done
```
触发:手动 / 每卷开卷前自动重跑。

### 2.2 workflow: batch(主循环,每批一个实例)
```
drafting ──► feedback(读者 fanout,并行)──► review(审稿)
   ▲                                            │
   │            ┌───────────────────────────────┤
   │            ▼                               ▼
   └──── revision(按反馈修订)◄── 循环判定 ◄── 无红牌且均分≥阈值:提前通过
                                    │
                    轮数≥上限 或 有红牌 或 超预算 → [人工门②: 审批页]
                                                    │通过
                                                    ▼
                                    archivist(摘要+canon+commit)→ 下一批入队
```
护栏三条件(任一触发即停):红牌强制人工;循环轮数达 `loop_max`(默认 3);单批成本超 `budget_yuan`。

### 2.3 workflow: volume_end(卷末)
```
全员 fresh-session 重读本卷(reader-m/f/reviewer 各一) → 整卷优化意见汇总
   → author 整卷优化 → [人工门③: 卷终审] → tag vXX-final → 下一卷大纲任务
```

## 3. 配置体系(两层覆盖)

```yaml
# 全局默认 defaults.yaml(仓库内)
defaults:
  batch: { chapters: 4, loop_max: 3, budget_yuan: 15 }
  readers: { male: 2, female: 2 }
  reviewer: { persona: strict }
  thresholds: { auto_pass_score: 8.5 }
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

## 4. 作品工作区(内容与工具分离)

工具仓库(本 repo)与作品内容分离。每本书一个目录:

```
E:\novels\<书名>\
├── book.yaml               # 本书配置
├── canon/                  # 故事圣经(事实源,git 版本化)
│   ├── worldview.md  characters.yaml  foreshadowing.yaml  style.md
│   ├── fusion/             # 拆书融合档案( analyst 产出)
│   └── summaries/          # 每章摘要(archivist 维护,作者跨批上下文)
├── sources/                # 书源库:人工下载的 .epub + 拆书状态
├── outline/                # 卷纲/章纲(author 修改,git diff 可审)
├── reports/                # 调研 Agent 的风向报告、选书清单
├── manuscripts/            # vXX/bXX/chXX_草稿|修订稿.md
├── reviews/                # bXX-reader-m.json / bXX-reviewer.json
├── feedback-pack/          # 编排器合并后的反馈包(作者修订输入)
└── final/                  # 人工终审通过的定稿
```

Git 策略:状态每次流转自动 commit(draft-bXX / feedback-bXX / revision-bXX),卷末打 tag。作者改崩可 diff、可回滚;审批页直接看 diff。

## 5. 数据模型(SQLite,单文件起步)

```sql
books(id, title, dir, target_words, status, created_at)
workflows(id, book_id, kind, state, loop_round, config_json, created_at)   -- kind: research|batch|volume_end
tasks(id, workflow_id, role, session_id, status, prompt_ref,
      exit_code, tokens, cost_yuan, started_at, finished_at)               -- session_id = codex 会话指针
task_events(id, task_id, seq, type, payload_json, ts)                      -- codex --json 事件流
feedbacks(id, task_id, reader_role, score, abandon_risk, payload_json)     -- 读者结构化反馈
reviews(id, task_id, verdict, red_cards_json, score)                       -- 审稿结论
approvals(id, workflow_id, kind, payload_json, decision, decided_at)
canon_versions(id, book_id, path, git_commit, note)
```

起量(多机/多书并行)后再迁 Postgres,表结构不变;队列同理由 SQLite 轮询换 RQ,接口已抽象。

## 6. 技术选型与理由

| 组件 | 选择 | 理由 | 以后可换 |
|---|---|---|---|
| 编排 API | Python 3.12 + FastAPI | 子进程管理顺手,SSE 原生支持 | — |
| 队列/调度 | **SQLite tasks 表 + 常驻 worker 轮询** | 单机单用户,少一个 Redis 依赖;任务量(≤10 并发)远够 | RQ / Temporal |
| Agent 驱动 | codex exec --json 子进程 | 会话指针、事件流、sandbox 全齐 | — |
| epub 解析 | ebooklib + bs4 → 分章 txt | 拆书员按章喂上下文 | — |
| 前端 | FastAPI 直出静态页(demo 演进),SSE 推事件 | 先跑通,好看后面再换 Next.js | Next.js |
| 成本统计 | codex 事件流里的 token 用量 × 单价表 | 仪表盘成本磁贴的数据源 | — |

## 7. 仓库结构(工具本体)

```
multi-agent-novel-creator/
├── ARCHITECTURE.md          # 本文档
├── defaults.yaml            # 全局默认配置
├── orchestrator/            # FastAPI:api.py state.py queue.py
├── worker/
│   ├── engine.py            # 状态机流转(三条 workflow)
│   ├── runner.py            # codex exec 子进程 + JSONL 落库
│   └── guards.py            # 三护栏:红牌/轮数/预算
├── agents/
│   ├── author/AGENTS.md     personas/reader-m-*.md  reader-f-*.md
│   ├── reviewer/AGENTS.md   analyst/AGENTS.md       researcher/AGENTS.md
│   └── schemas/             # reader_feedback.schema.json  review.schema.json
├── web/                     # 仪表盘(demo/index.html 演进)+ SSE
├── db/schema.sql
└── demo/                    # 本轮 UI demo(留档)
```

## 8. 里程碑

- **M1 单批链路(先跑通)**:配置一本书 → author 写 1 批 → reader/reviewer 真实调用 → 反馈包落盘。CLI 触发,无 UI。
- **M2 审批闭环**:红牌/轮数/预算三护栏 + 审批 API + git 自动 commit。
- **M3 仪表盘接真数据**:五个页面替换 demo 假数据,SSE 实时事件。
- **M4 调研与拆书**:research workflow + epub 摄取 + 开书向导页。
- **M5 卷末工作流**:fresh-session 重读 + 整卷优化 + 卷终审。

## 9. 风险与对策

| 风险 | 对策 |
|---|---|
| 作者 Agent 长篇后文风漂移 | 跨批必新会话 + canon/summaries 摘要层;style.md 锁定文风样本 |
| 多读者意见互相矛盾 | 反馈包由编排器合并(不做仲裁),矛盾点列为作者"酌情"项 |
| 成本失控 | 预算字段贯穿 book.yaml/任务表/仪表盘,超预算熔断 |
| 拆书版权 | 融合档案只提炼结构要素(节奏/钩子/人设公式),原文不进 canon、不进正文语料 |
| codex exec 挂死 | runner 硬超时(默认 30min)+ 指数退避重试 ≤3 次,失败转人工 |
