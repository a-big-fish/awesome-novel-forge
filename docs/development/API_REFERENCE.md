# 本地 API 索引

基址：`http://127.0.0.1:8650/api/pipeline`。仅本机回环；写请求必须带：

- `X-Pipeline-Session`：来自 `GET /bootstrap` 的当前进程会话；
- `Idempotency-Key`：1–128 字符稳定键；
- 同源 `Origin`（如浏览器发送）。

错误返回 `{"error": "...", "code": "E_..."}`；常见 `E_VALIDATION`、`E_CONFLICT`、`E_AUTHORIZATION`、`E_NOT_FOUND`、`E_INTERNAL`。

## GET

| 路径 | 用途 |
|---|---|
| `/health` | 服务/版本/schema/固定技能完整性 |
| `/metrics` | HTTP/写作/发布器/性能/setup/global_reviews/supervisor 聚合 |
| `/bootstrap` | 当前会话 token |
| `/overview` | 书桌概览 |
| `/capabilities` | 阶段/功能/角色 |
| `/books/{id}` | 书详情（文档、运行、审阅、监督、锁、共享摘要） |
| `/proposals/{id}` | 开书建议 |
| `/writing-runs/{id}` | 写作运行 |
| `/writing-runs/{id}/final-message` | AI 最终返回消息（只返回 run_id/available/message） |
| `/writing-runs/{id}/review-bundle` | 审阅包（正文/设定/大纲/diff） |
| `/books/{id}/publisher` | 发布器连接/作品/最近操作 |
| `/books/{id}/publisher/share` | 当前书共享契约 |
| `/books/{id}/publisher/setup` | 发布器安装/运行状态 |
| `/books/{id}/locks` | 书级锁历史 |
| `/books/{id}/documents` | 设定/大纲文件列表 |
| `/books/{id}/documents/content?path=` | 文档内容 |
| `/books/{id}/documents/history?path=` | 文档历史 |
| `/books/{id}/documents/diff?path=&from_version=&to_version=` | 文档 diff |
| `/books/{id}/global-reviews` | 全局审稿列表 |
| `/global-reviews/{id}` | 全局审稿详情 |
| `/books/{id}/supervisors` | 监督会话列表 |
| `/supervisors/{id}` | 监督会话详情 |
| `/logs?level=&event=&limit=&after_id=` | 结构化日志（脱敏） |
| `/settings` | 发布工作台装配状态（publisher_enabled/running/installed） |
| `/market/workbench?kind=market|platform` | 原生市场工作台报告/任务/配置/资源 |
| `/market/jobs/{id}` | 原生市场任务详情 |
| `/market/resources?workers=&mode=` | 平台采集资源检查 |
| `/setup/readiness` | 环境就绪（远程 guest 已屏蔽） |
| `/setup/jobs/{id}` | 环境任务 |
| `/error-catalog` | 错误解释目录 |
| `/market/reports` | 旧市场报告只读列表 |
| `/consoles/{kind}/{id}` | 任务控制台（proposal/writing/release） |
| `/books/{id}/release-profile` | 最新发布资料 |

## POST

| 路径 | 用途 |
|---|---|
| `/workspaces` | 创建新书工作目录 |
| `/workspaces/pick-directory` | 本机目录选择器（远程 guest 屏蔽） |
| `/setup/model-config` | 保存模型网关配置 |
| `/setup/models` | 拉取模型列表 |
| `/setup/actions` | 启动环境任务（可带 `params`） |
| `/setup/jobs/{id}/cancel` | 取消环境任务 |
| `/settings/publisher` | 打开/关闭发布工作台装配（可带 book_id/book_dir 立即启动发布器） |
| `/market/jobs` | 启动原生市场/平台报告任务 |
| `/market/jobs/{id}/cancel` | 取消原生市场任务 |
| `/books` | 登记书 |
| `/books/{id}/rename` | 修改书名/重命名文件夹（安全校验+幂等） |
| `/books/{id}/delivery` | 切换发布开关（已有平台作品不可关闭） |
| `/books/{id}/integrity/{keep|restore}` | 文件完整性保持/恢复 |
| `/books/{id}/proposals` | 生成开书建议 |
| `/books/{id}/proposals/revise` | 自然语言修订 |
| `/proposals/{id}/answers` | 保存问题回答 |
| `/proposals/{id}/confirm` | 确认开书简报 |
| `/books/{id}/writing-runs` | 提交规划/正文/返修运行 |
| `/writing-runs/{id}/execute` | 启动 queued 运行 |
| `/writing-runs/{id}/followup` | 续接/回答 |
| `/writing-runs/{id}/cancel` | 取消运行 |
| `/writing-runs/{id}/review` | 审阅通过/退回 |
| `/writing-runs/{id}/start-drafting` | 规划通过后启动首批正文 |
| `/writing-runs/{id}/continue-next` | 已批准批次后继续下一批（可带 `max_chapters`/`max_total_chapters`） |
| `/writing-runs/{id}/revise` | 对已批准批次发起返修 |
| `/books/{id}/continue-authorizations` | 授予有界继续授权 |
| `/books/{id}/documents/save` | 保存文档新版本（带 `expected_sha256`） |
| `/books/{id}/documents/restore` | 恢复历史版本（生成新版本） |
| `/books/{id}/documents/impact` | 预览影响（不写入） |
| `/books/{id}/global-reviews` | 发起全局审稿（排队） |
| `/global-reviews/{id}/execute` | 执行 queued 全局审稿 |
| `/global-reviews/{id}/cancel` | 取消全局审稿 |
| `/global-reviews/{id}/to-revision` | 问题转局部返修 |
| `/books/{id}/supervisors` | 启动监督续写 |
| `/supervisors/{id}/{pause|resume|cancel}` | 监督控制 |
| `/books/{id}/release-profile/generate` | 生成发布资料 |
| `/release-profiles/{id}/confirm` | 确认发布资料 |
| `/release-profiles/{id}/draft` | 保存发布资料草稿 |
| `/books/{id}/publisher/prepare` | 准备开书表单 |
| `/books/{id}/publisher/create` | 确认创建平台作品 |
| `/books/{id}/publisher/plan` | 生成完本前 10 章计划 |
| `/books/{id}/publisher/batch` | 提交批次 |
| `/books/{id}/publisher/verify-author` | 作者端只读正文核验 |
| `/publisher-operations/{id}/refresh` | 刷新发布器操作回执 |

## 说明

- 真实平台写动作只通过本机 `fanqie-auto-publish`；本 API 不直接写发布器数据库或浏览器。
- 朋友书桌使用[独立接口](../../pipeline/remote_api.py)，仅开放[权限清单](../pipeline/PRD_PUBLIC_FRIEND_ACCESS.md)内的路由。支持开书保存、选文修订、任务进度、设定与大纲版本管理、批次审阅和单书导出。禁止访问本机设置、目录选择器、市场、发布、全局审稿、监督、原始日志及锁管理。
- 书稿内容按作品权限返回。业务响应不回显 Cookie 或 API Key；日志与指标只保留脱敏/聚合信息。
