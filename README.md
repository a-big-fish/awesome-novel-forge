# 笔阵 · 多 Agent 小说工场

M0 mock MVP:先不接真 Agent,用假 runner 打通「创作 → 阅读/审稿 → 自动返修循环 → 人工确认 → 归档」的最小闭环。

## 当前状态（2026-09-24）

- 创作状态机与 Web 工作台可运行，市场情报已拆分为“市场风向”和“平台雷达”两个独立模块。
- 平台雷达当前完成番茄长篇、番茄短篇适配；榜单和作品事实由固定采集器获取，分析口径由项目级 Skill 管理。
- 市场报告支持精简日志与全量日志双层归档、同周期校验后覆盖、失败保留上一份有效报告。
- 模型层默认沿用本机 Codex CLI；也可在配置页保存自定义 Base URL、API Key 和模型池，通过 `/models` 拉取候选模型，并按顺序故障切换。
- 自动化测试覆盖模型配置、报告模块隔离、日志、采集解析与报告发布。真实番茄页面和第三方模型网关仍属于运行时外部依赖，上线前需各完成一次端到端验证。

## 已实现

- SQLite 状态库:`books / workflows / tasks / task_events / feedbacks / reviews / approvals / canon_versions / chapters`
- 批工作流状态机:`idle → drafting → feedback → revision → waiting_approval → done`;MVP 审批只确认,不驳回
- 可配置参数:每批章节数、男/女读者数、审稿人风格、循环上限、预算、单价、自动通过分
- MockRunner:从 `fixtures/` 拷贝产物,模拟任务耗时、token 成本与产物路径
- 护栏:红牌触发返修;循环轮数、预算熔断、自动达标后等待人工确认
- 反馈合并:读者评分按男频/女频聚合,矛盾意见原样并列
- 作品工作区 git 版本化:通过/人工通过后自动 commit
- 市场风向模块：保留项目原有 `prompt/_template/market_researcher.md`，由 `OriginalMarketRunner` 调用 `codex exec`，生成 `E:/novels/风向报告/*.md`
- 平台雷达模块：承载借鉴的按平台扫榜策略；当前适配番茄长篇与短篇，后续起点/晋江/七猫等策略也在此扩展，报告写入 `E:/novels/平台雷达/*.md`
- 报告日志双层归档：报告绑定精简日志写入各自报告目录的 `logs/`，全量日志按执行日期写入 `.logs/YYYY-MM-DD/<module>-job-N/`
- 项目级平台 Skill:`plugins/novel-market-scan`；固定采集器负责事实，Skill 负责长/短篇分析，后台仍由 `MarketRunner` 与状态机驱动
- 静态 UI Demo:`demo/index.html`

## 快速运行

```powershell
cd E:\novels\multi-agent-novel-creator
python -m unittest discover -s tests -v
python scripts\demo_m0.py
```

 Demo 会建立《雾锁长河》示例工作区,执行一批 mock 流水线:
第一轮红牌自动返修,第二轮到达人工设定的轮次上限后等待人工确认;确认后归档。

## 默认配置

见 `defaults.json`。每本书可用工作区内 `book.json` 覆盖。

## 下一步

- M1:把 `MockRunner` 换成 `CodexRunner`,接入真实 `codex exec`
- M2:补 FastAPI + SSE,把 `demo/index.html` 接到 SQLite 真数据
- M3:调研与 epub 拆书工作流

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
- `GET /api/model-config`
- `POST /api/model-config`
- `POST /api/model-config/models`
- `POST /api/model-config/reset`
- `POST /api/approvals/{id}/decision`
- `GET /api/demo/reset`

## 项目级市场 Skill

仓库 marketplace 位于 `.agents/plugins/marketplace.json`,插件位于
`plugins/novel-market-scan/`。安装后,新开的 Codex 会话可发现
`$novel-market-scan`;后台市场任务不依赖自动发现,而是显式读取同一份
`SKILL.md`、对应长短篇规范与采集事实后交给 `MarketRunner` 执行。

当前开放 `fanqie-long` 与 `fanqie-short`。两者共享番茄榜单/作品详情事实，但使用不同分析规范。集成采集器现在直接读取番茄官网 SSR HTML 与作品详情页，**不依赖全局 `agent-browser`，也不要求预先启动 9222 CDP Chrome**；上游 `story` 0.7.10 的脚本和规范仍固定保存在插件目录中作为策略来源。默认采集失败即中止，防止模型拿历史印象冒充当期榜单；仅开发调试时可设 `MARKET_COLLECTOR_REQUIRED=0` 观察明确标注数据缺口的降级流程。其他平台后续在“平台雷达”模块扩展。
