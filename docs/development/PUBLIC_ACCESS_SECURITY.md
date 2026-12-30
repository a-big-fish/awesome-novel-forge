# 公网访问与多用户安全边界（设计，不是已启用）

> 2026-12-24 作者决定：先完善本地 MVP，公网共创/沙箱/审批 agent 后置。产品范围、安全验收与阶段门以 [公网共创访问与意图审批 PRD（后置草案）](../pipeline/PRD_REMOTE_ACCESS_APPROVAL.md) 为准；本文保留为安全技术备忘与已落盘的应用层试验说明，不代表已上线。

状态：2026-12-24 仅完成方案与 GitHub 仓库准备；**未开启任何公网入口，未部署沙箱/登录**。本地只读指标面板已实现。

## 远程单目录模式（应用层，2026-12-24 新增）

- 新参数 `--remote-root E:\novels\remote`；不指定数据库时默认 `E:\novels\remote\.penzhen\pipeline.db`，与作者库分开。
- 启动时拒绝数据库或任何既有书目录位于远程根之外的数据库；新建工作目录/登记书籍必须经 realpath 校验位于根内。越界 `..`/外部绝对路径/解析到外部的符号链接会得到 403。
- guest 模式禁用 `setup/*`（只读 readiness 除外）、模型配置/安装、本机目录选择器、发布资料、发布器与 delivery；图书/写作/提案/指标保留。UI 隐藏“启动准备/发布资料”和文件夹选择按钮。
- 远程模型配置固定为 `<root>\.penzhen\model-config.json`，市场报告固定读 `<root>\市场资料`；避免继承作者 `.lllm_config` 和外部市场目录。
- 已用隔离服务实测：外部工作目录 403、根内创建 201；setup models/pick-directory 403；metrics 200。测试 `tests/test_pipeline_remote_access.py`。
- **仍不是 OS 级沙箱**：Codex 子进程仍以当前 Windows 用户运行，读取系统/技能目录和执行工具没有独立 AppContainer/用户边界。可防止应用 API 把文件写/登记到根外，但不能宣称“任何 shell 都无法读/操作外部目录”。真实给朋友前仍需独立低权限账号/容器/VM。审批 agent 尚未实现，不能替代该边界。

## 不可直接暴露的现状

- `python -m pipeline.server` 只绑定回环地址，写请求有同源 `X-Pipeline-Session` 和 `Idempotency-Key`，但这只防普通跨站，不是用户登录或授权系统。
- 进程与作者本人同 Windows 账号；模型可以执行 shell、读写该账号可访问的目录。前端的目录校验不是操作系统沙箱。
- 启动准备页可以安装软件、修改模型网关、启动发布器；发布器可操作真实平台账号。朋友不应拥有这些权限。
- 在没有后端鉴权、角色隔离和文件系统隔离前，禁止把 8650 暴露到公网或 Tailscale 共享网络。

## 推荐的最小公网方案（下一阶段实现）

1. **入口**：Cloudflare Tunnel，不开放路由器端口；`cloudflared tunnel route dns` 把 `hunaochufang.xyz` 的子域指向本机回环服务。Cloudflare Access 只允许指定朋友邮箱/一次性验证码，并对所有路径生效。无需“全公开”的登录页可由 Access 处理。
2. **两个角色**：
   - 作者（本机）：完整能力，含设置、发布资料、发布器、核验、安装；
   - 朋友（公网）：仅创建/编辑 `E:\\novels\\remote` 内的项目、开书建议、写作/审稿、读性能；不能访问设置、模型 Key、发布器、诊断原始日志。
3. **真正隔离执行**：不要以作者 Windows 账号运行公网 agent。使用独立 VM/容器/低权限系统用户，唯一可写的业务挂载是 `E:\\novels\\remote`，代码与固定技能只读挂载，另给独立临时目录；不挂载个人目录、Cookie、`.lllm_config`、发布器、生产 DB。
4. **应用层第二道门**：添加服务端 allowed roots（例如 `PIPELINE_REMOTE_ROOT=E:\\novels\\remote`，规范化 realpath 后拒绝出来），统一约束所有 pick/create/detail/write/read/artifact/console/import 路径；对 shell/工具执行也要限制到同一根，不能只在浏览器检查。
5. **凭据与网络**：公网进程使用只读代理或独立受限 API Key，设置每日额度；屏蔽子进程向外网任意连接，平台发布器不进入该环境。日志、错误、导出不得返回 Key/Cookie/完整正文。
6. **审计与备份**：记录谁在何时调用哪些路由，备份只留在作者侧；朋友本地稿可下载/导出，但不删除作者数据。

### Cloudflare 操作清单（待做，不要现在执行）

- 安装 `cloudflared`，`cloudflared tunnel login`；
- `cloudflared tunnel create novel-forge`，写本地 config，ingress 指向 `http://127.0.0.1:8650`；
- 在 Cloudflare DNS 为子域建立 tunnel；在 Access 建只允许朋友邮箱的 application；
- 应用侧必须先完成角色隔离、目录根限制与独立运行账号，再启用 tunnel；
- 本地仍可单独用 `http://127.0.0.1:8650/`；禁止 `--host 0.0.0.0` 或直接端口转发。

## GitHub

- 已配置本地 remote `origin https://github.com/a-big-fish/awesome-novel-forge.git`，**未 push**。
- 已加 `.github/ISSUE_TEMPLATE/*`、PR 模板和拒绝提交配置/数据库的 CI。
- 当前工作树有大量并行改动；不能把它们混为一个提交。推送前需要：确认 `.lllm_config`、Cookie、`db/pipeline.db`、`.local-tools` 从未进入历史；扫描历史敏感信息；若曾暴露立即轮换 Key；再拆分、审阅、提交、推送。
- 本文件与模板不包含任何真实密钥或正文。

## 性能面板（本地已实现）

- 本地只读指标：`GET /api/pipeline/metrics` 聚合 API 路由延迟/错误率、写作运行耗时/首事件/首条 agent_message、发布器操作、性能检测点、setup、全局审稿、监督会话。
- 结构化日志：`GET /api/pipeline/logs` 只读过滤；递归脱敏，不返回正文、路径、Key、账号、Cookie 或任务原始命令。
- 性能检测点写入 `performance_checkpoints`（默认保留最近 5000 行/30 天）；指标只返回聚合数。
- 远程 guest 仍只允许聚合 `/metrics`；`/logs`、`/locks`、`/setup/*`、发布器/文档/审稿管理等路由已屏蔽。公网/远程仍后置，不启用。
