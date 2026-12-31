# 当前本地 MVP 架构（2026-12-25）

本文描述 `pipeline/` 生产主线；旧 M0 `worker/`、`orchestrator/`、`db/ui-demo.db` 与旧市场页面只作历史资料，不是新流水线事实来源。

## 1. 总览

```text
作者浏览器（web/pipeline_v4，本地静态 SPA）
        │ 同源 + X-Pipeline-Session + Idempotency-Key
        ▼
pipeline/server.py（回环 HTTP API、静态文件、后台执行器）
        │
        ├─ proposals.py ── Codex CLI（开书建议/修订）
        ├─ writing.py ──── Codex CLI（规划/正文/返修）+ gates.py
        ├─ documents.py ── 设定/大纲不可变版本 + 影响提示
        ├─ book_locks.py ─ 书级租约锁（write/global_review/supervisor）
        ├─ global_review.py ─ 整书只读审稿
        ├─ supervisor.py ─ 作者批准后按预算排队下一批
        ├─ release_profiles.py ─ 20,000 字/前 10 章门 + 发布资料确认
        ├─ publishing.py / publisher_http.py ─ 本机发布器桥接
        ├─ publisher_setup.py / environment.py ─ 安装/启动/停止/当前书共享
        ├─ settings.py ─ 发布工作台装配开关（publisher_enabled）
        ├─ book_admin.py ─ 书名/文件夹安全重命名与路径同步
        ├─ market_workbench.py ─ 原生市场工作台（只读复用旧 runner）
        ├─ author_verify.py ─ 作者端只读正文核验
        ├─ observability.py / metrics.py ─ 脱敏日志与性能检测点
        └─ store.py ─ SQLite 生产库 db/pipeline.db + 顺序迁移
```

## 2. 数据流

1. **开书建议**：作者想法 → `BookProposalDraft` → 问题回答/自然语言修订 → 作者确认 `BookProposalVersion`。
2. **规划/正文**：确认简报 → `WritingRunService` 有界任务（每批最多 3 章）→ Codex CLI → 本地 Gate → `awaiting_review`。
3. **审阅/返修**：作者通过/退回；已批准批次可发起 `revision` run；返修批准后原批次 `superseded_by_run_id`。
4. **版本化设定/大纲**：`DocumentService` 保存/恢复生成不可变版本；写作运行绑定输入/输出 bundle 摘要，文档变化使旧审阅失效。
5. **发布资料**：前 10 章已批准且固定技能字数 ≥ 20,000 → `story-publish` 草案 → 作者补全/确认 → `ReleaseProfileVersion`。
6. **平台动作**：发布器桥接只调用本机 `fanqie-auto-publish`；持久幂等键、任务/回执、作者端只读核验；不直接写发布器数据库或浏览器。
7. **观测**：请求/任务/锁/审阅/发布器操作写 `events`、JSONL 日志与 `performance_checkpoints`；`/metrics` 只返回聚合值。

## 3. 关键数据表

| 表 | 用途 |
|---|---|
| `books` | 书、目录、发布开关、平台作品关联 |
| `proposals` | 开书建议草稿/确认/替代版本 |
| `writing_runs` | 规划/正文/返修运行、状态、Gate 版本、文档 bundle 摘要、superseded 关系 |
| `artifact_versions` / `gate_results` / `gate_evaluations` | 内容寻址版本与 Gate 证据 |
| `continue_authorizations` / `review_decisions` | 有界继续授权与审阅决定 |
| `document_versions` | 设定/大纲不可变版本、来源、恢复关系 |
| `book_locks` | 书级租约锁（部分唯一索引保证单活动锁） |
| `global_review_runs` | 整书只读审稿运行与问题清单 |
| `supervisor_sessions` | 监督续写预算、状态、退避、已排队批次 |
| `release_profiles` | 发布资料草稿/确认/替代版本 |
| `publisher_operations` | 发布器桥接操作、幂等键、job/回执 |
| `market_jobs` | 原生市场工作台任务（市场风向/平台雷达） |
| `app_settings` | 发布工作台装配开关等本地设置 |
| `performance_checkpoints` | 性能检测点（有保留上限/过期清理） |
| `events` / `commands` | 审计事件与本地命令幂等 |

## 4. 锁与幂等

- **书级锁**：`BookLockService` 在 `BEGIN IMMEDIATE` 中获取；同书最多一个未释放锁；过期锁可回收；释放需匹配 owner。写作运行在 `queued/running` 期间持 `write` 锁；全局审稿持 `global_review` 锁；监督器只调度，不长期持锁。
- **本地命令幂等**：`PipelineStore.run_command/save_command_result` 同键同类型/载荷返回原结果，不同载荷拒绝。
- **发布器幂等**：调用方带稳定 `Idempotency-Key`；发布器持久去重、按请求查 job；未知结果不换键重试。
- **文档保存**：带 `expected_sha256`；当前摘要不一致返回冲突，不静默覆盖；保存/恢复受书锁保护。
- **发布工作台装配**：`app_settings.publisher_enabled` 默认 false；关闭时一键启动只处理写作环境，打开后依次检查发布器仓库/依赖/服务/Chrome/作者端登录；关闭时若存在进行中的平台任务会拒绝停止。
- **书名/文件夹重命名**：书名随时可改；文件夹名仅在未创建平台作品、无活动/待审写作任务、无书锁、无活动全局审稿/监督会话、无活动发布器操作、目标目录不存在且名称合法时允许；移动后同步 `books.directory`、`release_profiles.file_path`、`publisher_operations` 路径，失败回滚。

## 5. 观测

- JSONL 日志：`.pipeline-runtime/logs/pipeline.jsonl`（生产库在项目根时）；递归脱敏 `api_key/token/secret/authorization/cookie/password`、camelCase 敏感键、`sk-*`、`Bearer`、赋值式密钥。
- 性能检测点：HTTP 请求、写作执行、Gate、提案生成/修订、发布资料生成、发布器操作、环境任务、全局审稿、监督 tick、文档保存。
- 查询：`GET /api/pipeline/logs`（过滤/分页）、`GET /api/pipeline/metrics`（HTTP/写作/发布器/性能/setup/global_reviews/supervisor 聚合）。

## 6. 边界

- `market/` 与 `vendor/oh-story-personal-dev/` 只读；除市场工作台适配器外，新流水线不导入旧 `worker`/`market`。
- 例外：`pipeline/market_workbench.py` 是唯一允许只读复用旧 `market/` 与 `worker.market_runner`/`worker.original_market_runner` 的适配器；不修改旧模块，不依赖旧 8642 服务。
- 朋友书桌使用 [remote_server](../../pipeline/remote_server.py) 验证应用身份，[remote_api](../../pipeline/remote_api.py) 提供共享作品与版本操作，[remote_jobs](../../pipeline/remote_jobs.py) 管理审批与执行队列。开书信息由 [remote_opening](../../pipeline/remote_opening.py) 同步，控制台由 [remote_progress](../../pipeline/remote_progress.py) 提供事件摘要。
- 朋友书桌与作者工作台分用数据库、书目录和配置。独立实例没有操作系统级沙箱。部署见[远程启动与参数手册](GUEST_RUNBOOK.md)。
- 完整插件化、独立调查模块仍后置；旧市场工作台已原生融合到新 UI，旧 8642 仅保留历史兼容入口。
- 旧发布器原生工作台保留共存；两套 UI 共用同一后端与持久幂等。
