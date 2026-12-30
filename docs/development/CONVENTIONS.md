# 开发规范与目录边界

适用基线：[PRD v4.0](../pipeline/PRD_INVESTIGATE_WRITE_PUBLISH_REVIEW.md)、[WBS](../pipeline/WBS_MVP.md)；当前状态见 [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)。

文档总入口见 [docs/README.md](../README.md)；运行/排障见 [RUNBOOK.md](RUNBOOK.md)，当前架构见 [ARCHITECTURE.md](ARCHITECTURE.md)，测试见 [TESTING.md](TESTING.md)，API 见 [API_REFERENCE.md](API_REFERENCE.md)。

## 1. 目录规范

### 本仓库

| 路径 | 用途 | 读写边界 |
|---|---|---|
| `pipeline/` | 新 MVP 的公共编排模块、迁移、契约和只读服务端 | 新功能放这里；不得反向导入旧 `worker.engine` 或 `market` |
| `pipeline/migrations/*.sql` | 生产业务库顺序迁移，由 `PRAGMA user_version` 管理 | 不修改已执行迁移；结构变更加新编号文件 |
| `pipeline/schemas/` | 模型/数据契约 JSON Schema（例如任务结果信封） | 版本化、可测试，模型不能改它 |
| `vendor/oh-story-personal-dev/` | 固定个人定制技能快照、许可证、来源、清单 | 只读；升级必须显式换基线；禁止写 pycache/临时产物 |
| `scripts/` | 人工触发的一次性构建/运维脚本（如固定技能物化） | 不当作流水线运行入口；必须显式目标与原因 |
| `tests/fakes/` | 假 Codex 等可执行测试夹具 | 只用于测试；不能作为生产适配器依赖或真实证据 |
| `web/pipeline_v4/` | 新笔阵 P0 只读 UI（本地静态文件） | 不使用外部 CDN、假数据或隐藏的“确认成功”按钮；旧 `web/index.html` 不在本次重写 |
| `docs/pipeline/` | 需求、证据、基线、WBS | 产品范围变化回写这里 |
| `docs/development/` | 实现规范、状态、验收记录 | 代码/验证变化同步这里 |
| `db/pipeline.db` | 运行期生产库（被 gitignore） | 不提交、不拿 `db/ui-demo.db` 代替；测试用临时库 |
| `vendor/.../skills/` vs `skills/oh-story` | 固定包 vs 旧市场热联接 | 两套不得混用；新流水线 resolver 不读环境变量、全局技能或 `skills/oh-story` |
| 用户书本工作目录 | 每本书自行选择：已存在父目录下的新子文件夹，由 `POST /api/pipeline/workspaces` 先创建 | 不由仓库或默认 `E:\novels` 强制；不接管非空目录，不覆盖；真实生成 CLI 的 cwd 是书目录 |
| 生成 CLI 模型运行 | 只读项目 `.lllm_config` 的项目网关；`--ignore-user-config` + 明文参数固定 provider/model；密钥只进子进程环境 | 缺配置或未明确 `USE_LOCAL_CODEX=false` 直接拒绝；不尝试官方 ChatGPT 账号/不静默回退；测试假 CLI 才可关严格门 |

### 发布助手（相邻仓，继续遵守其 `AGENTS.md`）

本次幂等改动集中在：`fanqie/idempotency.py`、`fanqie/web_jobs.py`、`fanqie/web_service.py`、`fanqie/web.py`、`frontend/src/api.ts` 的请求键及对应重建静态资源、新建定向测试。不得绕过业务核心另写发布器；后续完本自动封面改造另按 P4 计划最小修改 `book_setup`。市场模块文件随时可能由另一工作修改，不纳入这里。

## 2. 模块依赖与复用

```text
pipeline.errors
   ↑
pipeline.store ──→ pipeline.authorizations
   ↑
pipeline.contracts / process_utils
   ↑
pipeline.skills_pin / codex_adapter / publisher(contract+fake)
   ↑
pipeline.status / server（只读外壳）
```

- 公共层不依赖 HTTP/UI；`server.py` 只做投影，不把业务规则复制到 JavaScript。
- `CodexExecAdapter` 是独立写作执行边界：不改也不依赖市场 runner；上层决定业务重试；模型自述不是 Gate。
- `PublisherGateway` 现在只有契约和内存假实现；P4 才做真实 HTTP 适配和发布器自动封面/完本开书。假能力的 `name/note` 必须继续标明 fake。
- 新模块只使用 Python 标准库，测试用 `unittest`/已有 `.venv` 的 pytest；不往生产代码引入 Playwright/React 等依赖。
- 数据流单向：源文件/平台事实 → 适配器事实 → Gate/版本 → 作者/授权决定 → 命令。UI 不可写权威账本。
- 2026-12-25 新增本地模块：`documents`（版本化设定/大纲）、`book_locks`（书级租约锁）、`global_review`（整书只读审稿）、`supervisor`（有界自动续批）、`publisher_setup`（发布器安装/运行/当前书共享）、`observability`（脱敏 JSONL 日志与性能检测点）。它们只依赖 `store/errors` 或既有服务，不反向依赖 `server`/UI。
- 2026-12-30 新增 `book_admin`（书名/文件夹安全重命名与路径同步）、`settings`（发布工作台装配开关）、`market_workbench`（原生市场工作台适配器）。
- 市场工作台原生融合例外：`pipeline/market_workbench.py` 可只读复用旧 `market/` 与 `worker.market_runner`/`worker.original_market_runner`，但不得修改旧模块；旧 8642 服务不再是新 UI 的运行依赖。`pipeline/settings.py` 保存发布工作台装配开关。

## 3. 数据与命令约定

- **主键**：后端生成稳定 ID（`book-*`、`continue-*`、`review` 等）；外部请求另带客户端 `request_id`/`Idempotency-Key`。时间按 `+08:00`（Windows 无 tzdata 时用固定 UTC+8），不拿时间戳当版本。
- **内容寻址**：`artifact_versions.version_digest` 默认规范化 manifest 的 SHA-256；同摘要异 manifest 冲突，不覆盖。`GateResult` 与作者决定必须绑定版本。
- **本地命令幂等**：`PipelineStore.run_command/save_command_result` 同键同类型/载荷返回原结果，不同载荷拒绝。业务写入前先查，成功结果同事务落盘；这是入口层幂等，**不代替发布器持久幂等**。
- **继续授权**：`ContinueAuthorizationService` 只允许作者/登记代理按 Gate 通过、无硬问题、每批 1–3 章、累计最多 10 章签认；授权不包含平台动作；代理签认不是写手模型自批。决定不可超范围/不追溯旧版本。
- **发布器幂等**：调用方在 `Idempotency-Key`（或修订请求体 `client_request_id`）给稳定键；发布器自己持久去重、按请求查回原 job，冲突或活动占用显式拒绝。页面只做体验，不承担去重。
- **错误**：公共层抛 `pipeline.errors` 的 `ValidationError/ConflictError/AuthorizationError`（稳定 code）；发布器保留自己的 `FanqieError`。业务 UI 给原因与下一步，不用空结果冒充成功。

## 4. 验收与测试规范

1. 每个单元至少覆盖正常路径、一个拒绝/越界路径和一次幂等/重放（如适用）。测试用临时目录/临时库，不写真实书或平台。
2. 进程适配器测试可注入假可执行文件，但生产入口只给真实 `codex`；fake 不进入用户任务配置。
3. 阶段状态只以证据更新：定向测试通过、真实 Codex/平台证据、未覆盖风险分别写。不能用“编译通过”替代业务验收。
4. 不主动运行全量真实发布器测试或平台动作。发布器现有测试夹具与其并行改动有失配时，记录失败，不顺手改无关测试/生产逻辑来“刷绿”。
5. 任何假设改变写回 PRD/WBS/状态文档；不默默降低字数门、扩大授权、换官方技能或把 2.0 内容塞进 MVP。
