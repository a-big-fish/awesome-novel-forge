# 笔阵项目协作规范

本文件适用于 `E:\novels\multi-agent-novel-creator` 的当前 MVP 开发。开始改动前先读：

1. `docs/pipeline/PRD_INVESTIGATE_WRITE_PUBLISH_REVIEW.md`（v4.0，当前需求与验收口径）
2. `docs/pipeline/WBS_MVP.md`（分步任务与证据）
3. `docs/development/CONVENTIONS.md`（目录、模块和开发约束）
4. `docs/development/IMPLEMENTATION_STATUS.md`（真实完成状态与验证限制）

## 当前边界

- 市场工作台已原生融合到新 UI：`pipeline/market_workbench.py` 是唯一允许只读复用旧 `market/`、`worker.market_runner`、`worker.original_market_runner` 的适配器；不修改旧模块，不依赖旧 8642 服务。写作入口仍不依赖市场报告，市场工作台是独立可选模块。
- `skills/oh-story` 是原有热联接。新流水线只用项目内固定副本 `vendor/oh-story-personal-dev/`（提交 `8b187a7...`，个人定制基线，**非上游原版**），不改 `vendor` 内容，不自动跟随个人仓更新。
- 旧 `worker.engine`、`worker.runner.MockRunner`、`db/ui-demo.db` 是 M0 演示，不是新流水线事实来源。新代码放 `pipeline/`，生产库默认 `db/pipeline.db`。
- MVP 为番茄长篇**完本模式**、平台自动封面。作者端实际正文可读才是 P5 验收，不要求未签约完本作品读者公开。不能把回执、计划或本地预览写成成功。
- 写作用 Codex CLI + 固定技能；每批三章、`ContinueAuthorization` 内有界代理继续。创作不设十章硬上限；发布资料生成时才检查前 10 章与约 20,000 字门槛。不能自批或让写手模型自批。
- 发布器持久幂等是硬门。不要用 UI 禁用、重试等待、更多 FSM 分支替代后端持久去重。
- AI 选项按 PRD 明确填“否”并回读。不要恢复旧的合规待定或未授权自动发布设计。

## 开发要求

- 先更新/确认接口、数据契约和测试，再实现；每阶段按 WBS 的 G 门验收，不跳过。模拟、真实只读、真实平台写分别标注。
- 可复用公共逻辑放 `pipeline/` 的独立模块；不要引入依赖旧 M0 或市场模块的新代码。标准库优先，新增第三方依赖须先有明确理由与锁文件。
- 默认只监听回环地址；真实平台写只调用 `fanqie-auto-publish`，新写 API 需本机鉴权/Origin 检查与幂等。不得输出 Cookie、API Key、完整私有正文。
- 修改 AI 输出契约/提示词/版本时保留版本和来源；作者决定与模型建议分开。mtime 只提示检查，哈希/证据绑定版本。
- 变更后运行相关定向测试，更新 `IMPLEMENTATION_STATUS.md`；不把失败或未覆盖分支写成通过。没有用户具体范围授权，不执行真实开书/发布/返修或清空草稿。
- 发布器改动遵守其 `AGENTS.md`；本阶段不得覆盖其用户未提交工作。市场模块和相邻个人技能仓默认只读。

## 常用入口

```powershell
# 笔阵新流水线定向单测（标准库）
python -m unittest tests.test_pipeline_skills tests.test_pipeline_codex_adapter tests.test_pipeline_store tests.test_pipeline_publisher_gateway tests.test_pipeline_server -v

# P0 只读工作台；不给真实发布器传动作
python -m pipeline.server

# 发布器幂等定向验收（在 E:\novels\fanqie-auto-publish）
.\.venv\Scripts\python.exe -m pytest tests\test_idempotency.py -q
```
