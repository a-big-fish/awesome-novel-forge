# 测试说明

## 1. 测试分层

| 层 | 目的 | 位置 |
|---|---|---|
| 模块单测 | 每个独立模块的正常/拒绝/幂等/边界 | `tests/test_pipeline_*.py` |
| 服务端测试 | 路由、鉴权、幂等、远程 guest 屏蔽、指标/日志 | `tests/test_pipeline_server*.py`、`test_pipeline_metrics.py`、`test_pipeline_remote_access.py`、`test_pipeline_guest.py` |
| 跨模块集成 | 文档→写作→Gate→返修→监督→发布共享→观测 | `tests/test_pipeline_local_integration.py` |
| 性能冒烟 | 50 次文档保存、检测点记录、指标聚合 | `tests/test_pipeline_performance_smoke.py` |
| 浏览器烟雾 | 隔离临时库 + 无头 Chrome 检查新 UI 视图/保存/无 JS 错误 | 一次性脚本，不依赖仓库内浏览器；见下 |

## 2. 全量命令

```powershell
python -m unittest tests.test_pipeline_skills tests.test_pipeline_codex_adapter tests.test_pipeline_runtime tests.test_pipeline_store tests.test_pipeline_publisher_gateway tests.test_pipeline_proposals tests.test_pipeline_release_profiles tests.test_pipeline_writing tests.test_pipeline_gates tests.test_pipeline_publisher_facts tests.test_pipeline_publishing tests.test_pipeline_author_verify tests.test_pipeline_workspaces tests.test_pipeline_environment tests.test_pipeline_console tests.test_pipeline_market_context tests.test_pipeline_metrics tests.test_pipeline_workspace_integrity tests.test_pipeline_remote_access tests.test_pipeline_server tests.test_pipeline_server_p1 tests.test_pipeline_server_p2 tests.test_pipeline_server_publishing tests.test_pipeline_documents tests.test_pipeline_book_locks tests.test_pipeline_observability tests.test_pipeline_publisher_setup tests.test_pipeline_global_review tests.test_pipeline_supervisor tests.test_pipeline_local_integration tests.test_pipeline_performance_smoke tests.test_pipeline_market_workbench tests.test_pipeline_settings -q
node --check web/pipeline_v4/app.js
```

最近结果：**384 项通过**（2026-12-30）。

## 3. 模块覆盖

- `documents`：初始版本、保存/恢复、历史、diff、影响提示、`expected_sha256` 冲突、路径/符号链接/NTFS junction/大小拒绝、书锁、相同内容不新增版本、命令结果不重复存正文。
- `book_locks`：同书互斥、不同书并行、过期回收、心跳、owner 校验、幂等释放。
- `writing`：提交/执行/取消/续接、Gate 状态、返修、旧审阅失效、锁释放、输出摘要 fail-closed、supersede 防覆盖、监督有界续批。
- `global_review`：只读整书审稿、问题清单校验、锁冲突、取消、不同书并行、问题转局部返修、执行时锁归属/过期重取。
- `supervisor`：预算、暂停/恢复/取消、退避、连续失败停止、不自动批准、同书单 active 会话、两步幂等对账。
- `publisher_setup` / `environment`：状态机、安全下载、单实例、停止前 PID 校验、自定义端口健康检查、失败清理 junction、当前书共享、并行环境任务。
- `observability` / `metrics`：脱敏、JSONL 过滤、性能记录/清理、指标聚合、setup jobs 快照加锁。
- `server`：新路由、鉴权/幂等、远程 guest 屏蔽、日志/指标、后台监督循环。
- `market_workbench` / `settings`：原生市场报告列表、任务启动/取消/幂等/活动冲突、资源检查、发布工作台装配开关默认值/持久化/事件。
- `server` 新增：`/settings`、`/settings/publisher`、`/market/workbench`、`/market/jobs`、`/market/resources`、远程 guest 屏蔽。
- `server` 新增：`/writing-runs/{id}/final-message`（只返回 run_id/available/message）。

## 4. 浏览器烟雾

本轮用发布器 venv 的 Playwright + 本机 Chrome，对隔离临时库启动 8653 服务，覆盖：

- 启动准备卡片；
- 发布工作台装配开关（关闭/打开/关闭）、一键启动跳过发布环境与未选书提示；
- 原生市场双标签、报告列表、平台资源检查；
- 发布页未装配提示；
- 启动准备双栏：已完成默认 2 项、展开/收起、未完成全部展开；
- AI 最终回复对话框：消息精确匹配、不含运行 ID、关闭按钮/Escape；
- 发布工作台滑钮只发 settings 请求、不触发 readiness/settings 检查；
- 开书建议吸顶按钮与已有规划运行时的重复启动保护；
- 审稿双栏占位文案、选中后最终总结与工作台、左侧列表常驻；
- 无顶部“AI 恢复”按钮、运行历史“AI 最终回复”按钮保留；
- 导航活动红点、底部终端终止任务二次确认；
- 市场合并后 9 份报告/9 个类型徽标、无标签页；
- 发布资料间距 16/14px。
- 吸顶条浅绿底/深松绿边框；
- 最新运行取消后仍显示“继续生成下一批”；
- 监督面板默认折叠；
- 书名/作者想法可留空；
- 审稿快照回退第10章原文。
- 书名/文件夹重命名：卡片编辑、对话框、目录移动、发布资料路径同步、平台作品仅改书名。
- 设定与大纲列表/编辑器/保存；
- 审稿列表与全局审稿面板；
- 创作页监督面板；
- 发布页发布器安装状态与当前书共享；
- 系统页日志与指标。

结果：无 JS 错误；临时服务已关闭。该烟雾依赖本机 Chrome/Playwright，不纳入标准库单测。

## 5. 未覆盖/限制

- 未调用真实 Codex 生成；真实模型质量/费用不在本轮测试范围。
- 未触发真实平台开书/发布/返修；真实平台端到端需作者本人登录后复验。
- 未在缺依赖的干净机器上真实下载/安装发布器。
- 朋友书桌的[定向用例与验收说明](GUEST_RUNBOOK.md)区分模拟审批、真实登录及模型调用。手测时确认同一书桌的两个成员可见同一本书，预览切换不丢草稿，保存后可查看差异，ZIP 仅含设定、大纲和正文。没有 OS 级沙箱，未做真实越界测试。
- 旧发布器全量 pytest 未在本轮重跑；只跑本仓新流水线测试。
