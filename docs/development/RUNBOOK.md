# 笔阵本地运行手册

适用：Windows 本地单作者 MVP，`pipeline/` 主线。生产库默认 `db/pipeline.db`，不要用 `db/ui-demo.db` 代替。

朋友书桌单独运行。配置文件、启动参数和停用步骤见[远程启动与参数手册](GUEST_RUNBOOK.md)。

## 1. 启动与停止

```powershell
cd E:\novels\multi-agent-novel-creator
python -m pipeline.server
# http://127.0.0.1:8650/
```

- 只监听回环地址；不要绑定 `0.0.0.0` 或做公网端口转发。
- 当前服务若已在 8650 运行，不要重复启动；先检查：

```powershell
Get-NetTCPConnection -State Listen -LocalPort 8650
Invoke-RestMethod http://127.0.0.1:8650/api/pipeline/health
```

- 停止：结束监听 8650 的 Python 进程；重启后新代码才会加载。
- 旧市场工作台 8642 是独立历史服务；新 UI 的市场工作台已原生融合，不再调用 8642，也不修改 `market/`。
- 发布器 8770 与专用 Chrome 9222 按需启动；核心写作不依赖它们。

## 1.1 发布工作台装配开关

- 启动准备页“装配发布工作台”滑动开关默认关闭；关闭时一键启动只处理写作环境，不检查/启动发布器、Chrome、作者端登录。
- 打开开关后，一键启动按顺序检查：发布器仓库 → Python 环境 → 发布器服务（需先在书桌选择当前书）→ 专用 Chrome → 作者端登录。
- 打开开关时若已选当前书，会立即启动发布器服务（只共享当前书目录）；未选书时只保存装配状态并提示先选书。
- 关闭开关会停止发布器；若存在进行中的平台任务，后端拒绝关闭，避免中断平台动作。
- “检查作者端环境”按钮只检查登录状态，不会自动登录/处理验证码。

## 1.2 书名/文件夹重命名

- 书桌卡片“编辑”可改书名；书名随时可改，只改本地 `books.title`，不改平台作品标题。
- 文件夹名仅在未创建平台作品、无活动/待审写作任务、无书锁、无活动全局审稿/监督会话、无活动发布器操作、目标目录不存在且名称合法时允许。
- 重命名会移动书目录并同步 `books.directory`、`release_profiles.file_path`、`publisher_operations` 路径；数据库失败会回滚目录移动。
- 平台作品已创建或目录缺失时，对话框会禁用文件夹输入，只允许改书名。

## 2. 健康检查

```powershell
Invoke-RestMethod http://127.0.0.1:8650/api/pipeline/health
```

关注：`ok=true`、`database.schema_version=16`、固定技能 `integrity=verified`。

## 3. 数据库与迁移

- 迁移文件：`pipeline/migrations/*.sql`，按 `PRAGMA user_version` 顺序执行；不要修改已执行迁移。
- 重启服务会自动应用新迁移。迁移前建议备份：

```powershell
Copy-Item db\pipeline.db .local-tools\pipeline-before-YYYYMMDD.db
```

- 当前 schema 16；新增表：`document_versions`、`book_locks`、`global_review_runs`、`supervisor_sessions`、`performance_checkpoints`、`market_jobs`、`app_settings`。
- 迁移后核对：书数量、无 `queued/running` 写作运行、无未释放书锁、无 active 监督会话。

## 4. 日志与性能

- 结构化日志：`.pipeline-runtime/logs/pipeline.jsonl`（生产库在项目根时）；`GET /api/pipeline/logs?level=&event=&limit=&after_id=`。
- 服务 stdout/stderr：`.pipeline-runtime/server-8650.out.log`、`.pipeline-runtime/server-8650.err.log`。
- 任务控制台：`GET /api/pipeline/consoles/{kind}/{id}`（proposal/writing/release）。
- 性能聚合：`GET /api/pipeline/metrics`；持久检测点表 `performance_checkpoints`（默认保留最近 5000 行/30 天）。
- 日志不输出 Cookie、API Key、完整私有正文；排障材料也不要附这些内容。

## 5. 常见问题

| 现象 | 检查/处理 |
|---|---|
| 8650 端口占用 | 先查监听进程；不要重复启动。确认无活动运行后再重启。 |
| 页面仍是旧 UI | 服务进程未重启；重启 8650 后刷新页面。 |
| 模型生成被拒绝 | 检查 `.lllm_config` 的 `USE_LOCAL_CODEX=false`、BASEURL/模型/Key；启动准备页可检测。 |
| 写作/审稿提示“已有活动锁” | 查 `GET /api/pipeline/books/{id}/locks`；等待任务结束或取消；过期锁会在获取时回收。 |
| 文档保存冲突 | 文件已被外部修改；重新载入最新内容后再保存，不要绕过 `expected_sha256`。 |
| 发布器离线 | 启动准备/发布页检查 8770；需要作者本人登录专用 Chrome 9222。 |
| 无法重命名文件夹 | 检查是否已创建平台作品、是否有活动任务/书锁/发布器操作、目标目录是否已存在；平台作品已建时只能改书名。 |
| 一键启动没有检查发布器/Chrome/登录 | 先打开“装配发布工作台”开关；关闭时按设计只处理写作环境。 |
| 市场页没有报告/生成失败 | 检查 `market_jobs` 与 `GET /api/pipeline/market/workbench?kind=market|platform`；生成会调用本机 Codex CLI 与模型。 |
| 发布器已在运行但共享范围不同 | 先停止发布器，再从当前书重新启动；不要用父目录全量共享。 |
| 远程 guest 访问 setup/logs/locks 被拒 | 预期行为；远程试用走[独立朋友实例](GUEST_RUNBOOK.md)。 |
| 迁移后异常 | 停止服务，保留日志，使用迁移前备份恢复；不要手工改 `user_version`。 |

## 6. 测试

```powershell
python -m unittest tests.test_pipeline_skills tests.test_pipeline_codex_adapter tests.test_pipeline_runtime tests.test_pipeline_store tests.test_pipeline_publisher_gateway tests.test_pipeline_proposals tests.test_pipeline_release_profiles tests.test_pipeline_writing tests.test_pipeline_gates tests.test_pipeline_publisher_facts tests.test_pipeline_publishing tests.test_pipeline_author_verify tests.test_pipeline_workspaces tests.test_pipeline_environment tests.test_pipeline_console tests.test_pipeline_market_context tests.test_pipeline_metrics tests.test_pipeline_workspace_integrity tests.test_pipeline_remote_access tests.test_pipeline_server tests.test_pipeline_server_p1 tests.test_pipeline_server_p2 tests.test_pipeline_server_publishing tests.test_pipeline_documents tests.test_pipeline_book_locks tests.test_pipeline_observability tests.test_pipeline_publisher_setup tests.test_pipeline_global_review tests.test_pipeline_supervisor tests.test_pipeline_local_integration tests.test_pipeline_performance_smoke tests.test_pipeline_market_workbench tests.test_pipeline_settings -q
node --check web/pipeline_v4/app.js
```

## 7. 安全边界

- 真实平台开书/发布/返修必须由作者明确确认；不要用脚本自动处理登录/验证码。
- 发布器持久幂等是硬门；未知回执不要换新键重试。
- 不提交 `.lllm_config`、`db/pipeline.db`、`.local-tools/`、`.pipeline-runtime/`、Cookie、API Key 或完整私有正文。
- [朋友书桌](GUEST_RUNBOOK.md)与作者工作台使用独立数据库。同一 Windows 用户下没有操作系统级隔离。
