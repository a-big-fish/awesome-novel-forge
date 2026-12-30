# 本地 MVP 缺口实施契约（2026-12-25）

本文件是本次实现的模块边界与验收口径，不改变主 PRD 的历史真实验收事实，也不启用公网/远程。

## 1. 版本化设定/大纲/人物卡（`pipeline/documents.py`）

- 可编辑范围仅限书目录下 `设定/**/*.md` 与 `大纲/**/*.md`；拒绝绝对路径、`..`、符号链接逃逸、非 Markdown、超过 1 MB 的内容。
- 每次保存生成不可变 `document_versions` 行：`book_id/path/version/sha256/content/created_by/source/source_run_id/note/restored_from_id`。`source` 为 `initial|manual|run|restore`。
- 首次读取/保存时把现有文件登记为 `initial` 版本；写作运行结束后把实际变化登记为 `run` 版本。
- 保存必须带 `expected_sha256`（页面所见版本）时，当前摘要不一致返回 `ConflictError`，不静默覆盖。
- 历史、两版本 diff、恢复（恢复本身生成新版本，不删除旧版本）。
- 影响提示是确定性启发式：人物卡中提取的姓名/别名、细纲章号、旧文本关键行在其他设定/大纲/正文中的引用；只提示“可能受影响”，不自动改稿。
- `bundle_digest` 是全部设定/大纲文件 `(path, sha256, version)` 的规范化 SHA-256。写作运行提交时记录输入摘要，执行结束记录输出摘要；审阅时当前摘要必须等于输出摘要，否则旧审阅失效。

## 2. 书级锁（`pipeline/book_locks.py`）

- `book_locks` 每书最多一个未释放锁（部分唯一索引）；`kind` 为 `write|global_review|supervisor`。
- 锁有 `owner_id`、`acquired_at`、`heartbeat_at`、`expires_at`；过期锁可被回收并留事件，不永久锁死。
- 同书互斥、不同书可并行；释放必须匹配 owner（或显式管理员回收）。
- 写作运行在 `queued/running` 期间持 `write` 锁；全局审稿持 `global_review` 锁；监督器只调度，不长期持锁。

## 3. 已批准批次返修（`WritingRunService.request_revision`）

- 仅 `approved` 的 `drafting/revision` 批次可发起；必须填写修改要求；同书有活动任务/锁时拒绝。
- 新建 `mode='revision'`、`parent_run_id=原批次`、相同目标章范围的 queued run；不覆盖旧版本。
- 返修 run 通过 Gate 并由作者批准后，原批次写 `superseded_by_run_id`，发布资料门槛不再统计被替代批次；旧记录仍可查看。
- 返修不自动继续下一批；返修审阅仍走现有 Gate/审阅/快照 diff。

## 4. 全局审稿（`pipeline/global_review.py`）

- 独立 `global_review_runs`，整书根目录、只读沙箱、固定 `story-review` 技能；输出问题清单 JSON（`summary` + `issues[]`），不自动改稿/批准/发布。
- 同书单实例由书级锁保证；不同书可并行；取消/失败/超时释放锁。
- 问题可转成局部返修：按问题章号找最近已批准批次，调用 `request_revision`；找不到覆盖批次时明确拒绝。

## 5. 监督自动续写（`pipeline/supervisor.py`）

- 只监听“最新批次已由作者批准”的正文/返修批次，按预算自动调用 `continue_next` 排队下一批；**不自动批准、不自动过 Gate、不自动发布**。
- 预算：`max_batches`、`max_chapters`；每批最多 3 章；达到预算置 `completed`。
- 支持 `pause/resume/cancel`；失败指数退避，连续失败达到阈值置 `failed`；`tick` 幂等，不重复排队。
- 服务端后台线程周期调用 `tick`；测试直接调用 `tick`，不触发真实模型。

## 6. 发布工作台融合（`pipeline/publisher_setup.py` + `environment.py`）

- 状态：未安装/已安装未运行/已运行/不兼容；显示 GitHub 地址、安装命令、目标目录。
- 下载：先预览目标；拒绝覆盖非空目录；安全解压 zip；不执行未知脚本。
- 启动：单实例；持久化 PID/日志/共享范围；支持停止；已运行且共享范围不同则拒绝并提示先停止。
- 仅共享当前书：启动时用当前书目录建立隔离 workspace（Windows junction/符号链接），不把父目录全部书暴露给发布器；`PublishingBridge.current_book_share` 只返回当前书允许字段，不含其他书、Key、Cookie、原始日志。
- 环境任务按资源组互斥（Node/npm、发布器目录、发布器进程），不同资源可并行；每个任务独立进度/取消/日志。

## 7. 观测（`pipeline/observability.py`）

- 结构化 JSONL 日志：`.pipeline-runtime/logs/pipeline.jsonl`，字段 `ts/level/event/request_id/book_id/run_id/...`；递归脱敏 `api_key/token/secret/authorization/cookie/password` 与 `sk-*`。
- 性能检测点写入 `performance_checkpoints`：HTTP 请求、写作执行、Gate、提案生成、发布资料生成、发布器操作、环境任务、全局审稿、监督 tick、文档保存。
- `GET /api/pipeline/logs` 只读分页/过滤；`GET /api/pipeline/metrics` 增加 `performance`、`setup`、`global_reviews`、`supervisor` 聚合；不返回正文/路径/凭据。

## 8. 明确后置

- 公网/远程 8651、Cloudflare、OS 级沙箱、审批 agent：按 `PRD_REMOTE_ACCESS_APPROVAL.md` 保持后置，不启用。
- 完整插件安装/卸载、独立调查模块、脱离写作模块直接发布：按主 PRD 保持后置。
- 旧市场工作台完整 UI 迁移：本轮只保留现有只读报告/生成代理，不重写 `market/`。
