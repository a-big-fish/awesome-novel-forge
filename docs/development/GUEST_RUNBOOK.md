# 朋友书桌远程启动与参数手册

[成员使用说明](../../README.md) · [权限与审批](../pipeline/PRD_PUBLIC_FRIEND_ACCESS.md) · [验收记录](IMPLEMENTATION_STATUS.md)

本页给部署者使用。朋友打开受保护的 HTTPS 地址即可，不需要安装 Python、Codex 或隧道客户端。新机器先完成[首次配置](#setup)，已配置机器从第 1 节开始。另见[登录排查](#diagnose)和[停用与恢复](#stop)。

**开放前须知**　所有获准成员都能查看、编辑和下载已有作品，也能取消任务。网关账户承担模型费用。只邀请可信成员。独立数据库与虚拟环境不会隔离同一 Windows 用户的文件权限。

## 1. 日常启动

在 Windows PowerShell 中执行。每个新窗口先设置下面的路径变量。朋友实例可单独启动，不依赖作者工作台。

~~~powershell
$Repo = 'E:\novels\multi-agent-novel-creator'
$Remote = 'E:\novels\remote'
$Python = Join-Path $Remote '.guest-venv\Scripts\python.exe'
Set-Location -LiteralPath $Repo
Get-NetTCPConnection -LocalPort 8651 -State Listen -ErrorAction SilentlyContinue |
    Select-Object LocalAddress, LocalPort, OwningProcess
Test-Path -LiteralPath "$Remote\.penzhen\DISABLED"
~~~

如有监听记录，先核对进程，不重复启动。最后一条返回 `True` 表示已持久停用，请先看第 5 节。下面两种方式选一种。

### 前台运行

~~~powershell
& $Python -B -X utf8 -u -m pipeline.remote_server serve
~~~

看到监听 `127.0.0.1:8651` 的提示后保留此窗口。启动命令不会配置隧道、修改 DNS 或注册开机自启。

### 后台运行并记录日志

~~~powershell
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Log = Join-Path $Remote ".penzhen\guest-$Stamp"
Start-Process -FilePath $Python -WorkingDirectory $Repo -WindowStyle Hidden -PassThru `
    -ArgumentList '-B','-X','utf8','-u','-m','pipeline.remote_server','serve' `
    -RedirectStandardOutput "$Log.out.log" -RedirectStandardError "$Log.err.log"
~~~

### 如何判断已启动

1. 再次查看监听记录。后台启动返回的 PID 可能属于虚拟环境启动器，以实际监听 PID 和命令行为准。
2. 用无痕窗口访问受保护的书桌域名，未登录应转到 Access。直接访问回环端口缺少应用身份，收到 401 属于预期行为。
3. 受邀成员登录后应看到共享书单，未获准账号不能读取或下载。只看到登录页还不能确认回源成功。检查书单即可，无需新建作品或调用模型。

## 2. 命令与参数

独立入口见 [remote_server.py](../../pipeline/remote_server.py)。`-B` 不写字节码，`-X utf8` 启用 UTF-8，`-u` 让日志及时写出，`-m` 运行指定模块。

| 命令或参数 | 行为 | 注意事项 |
|---|---|---|
| `serve` | 启动朋友工作台 | 启动时校验目录、身份、库归属及模型配置，首次启动会建库 |
| `status` | 只读汇总任务、审批、用量和待核对 ID | 首次建库后可用，不能据此判断进程是否在线 |
| `disable` | 设置持久停用标记 | 阻止新访问，通知执行器取消任务，进程可能仍监听 |
| `resolve --job <ID> --checked-stopped-and-reviewed` | 人工结案一条 `unknown` 任务 | 仅在已停用且确认进程停止、文件和快照已核对时使用 |
| `--help` | 列出参数 | 不启动服务 |

~~~powershell
& $Python -B -X utf8 -m pipeline.remote_server status
~~~

**旧脚本兼容入口**　下列方式与 `serve` 使用同一端口和数据库，不能同时运行。以下四个参数只用于 `pipeline.server`。

~~~powershell
& $Python -B -X utf8 -m pipeline.server --host 127.0.0.1 --port 8651 --remote-root $Remote
~~~

| 参数 | 约束 |
|---|---|
| `--host` | 朋友实例只接受 `127.0.0.1` |
| `--port` | 可读 `PEN_PIPELINE_PORT`，常规默认 8650，朋友实例必须为 8651 |
| `--remote-root` | 可读 `PEN_PIPELINE_REMOTE_ROOT`，必须匹配固定工作根。两者均未设置时走本机模式 |
| `--database` | 可读 `PEN_PIPELINE_DB`，建议均留空。只允许指向朋友实例私有库 |

不要全局设置这些变量。两种远程入口都要求 `PEN_PIPELINE_MODEL_CONFIG` 未设置或为空。没有 `--enable`、`--restart` 或在线修改并发数的参数。

<a id="setup"></a>
## 3. 首次配置

### 本机准备

- 远程服务只绑定 `127.0.0.1:8651`，根固定 `E:\novels\remote`。入口 `python -m pipeline.remote_server serve` 直接加载远程模块，不装配市场、发布器或监督循环。旧 `pipeline.server --remote-root` 也必须显式指定 `--port 8651` 并满足相同身份约束。原本机工作台仍用 8650。
- 同 Windows 用户下的 Codex 有越界读取和影响其他进程的剩余风险。独立 Python 环境用于管理依赖，无法隔离操作系统权限。审批覆盖提交给 CLI 的提示，工具实际读取的后续文本、已恢复会话的全部历史不在审批覆盖范围。
- Windows x64、Python 3.11、可用的 Codex CLI 与 Node.js。为验证 Access JWT 使用 PyJWT 和 cryptography，依赖装入 `E:\novels\remote\.guest-venv`。使用独立目录并将权限限制到当前用户、SYSTEM 和管理员，勿放开数据目录权限。在新机器上仅当目录不存在时创建，使用该机已有 Python 3.11。

~~~powershell
Set-Location -LiteralPath E:\novels\multi-agent-novel-creator
New-Item -ItemType Directory -Path 'E:\novels\remote\.penzhen' -Force | Out-Null
if (-not (Test-Path -LiteralPath E:\novels\remote\.guest-venv)) {
    py -3.11 -m venv E:\novels\remote\.guest-venv
}
E:\novels\remote\.guest-venv\Scripts\python.exe -m pip install --only-binary=:all: --require-hashes -r requirements-remote.lock
E:\novels\remote\.guest-venv\Scripts\python.exe -m pip check
~~~

### Access 应用与私有配置

1. 按 [Cloudflare 自托管应用文档](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/) 选择 `Self-hosted and private → Add public hostname`，路径留空，覆盖精确主机的全部路径。先保护应用，再接通隧道。
2. 在 `Allow → Include → Emails` 中维护受邀邮箱。启用邮箱验证码时为应用单独选择 `One-time PIN`。不要添加 Bypass、通配放行或路径例外。
3. 在 `E:\novels\remote\.penzhen` 下创建以下两份 UTF-8 无 BOM 文件，替换占位值。保护私有目录，配置实值、用户邮箱、验证码和密钥不得提交仓库。已有部署请保留原拒绝名单。

`access.json` 由作者填写 Cloudflare Access 团队签发者、朋友应用的 64 位十六进制 AUD、准入模式与本机拒绝名单。所有获准成员共用全部远程书稿，均可新建、审阅、续写、取消任务、编辑设定与大纲、发起正文改稿和下载。只有本地准备完毕并明确进入受控验收时才将 `enabled` 改成 `true`。

~~~json
{
  "enabled": false,
  "issuer": "https://<团队名>.cloudflareaccess.com",
  "aud": "<朋友应用的 AUD>",
  "membership": "cloudflare_access",
  "blocked_emails": ["removed@example.com"]
}
~~~

| 字段 | 填写规则 |
|---|---|
| `enabled` | 布尔值。准备期间设为 `false`，准备开放时改为 `true`，并确认没有 `DISABLED` 标记 |
| `issuer` | 团队签发者地址，含 `https://`，末尾不带斜杠 |
| `aud` | 此 Access 应用的 64 位十六进制 AUD |
| `membership` | 当前使用 `cloudflare_access`，不可混填 `email` 或 `emails` |
| `blocked_emails` | 共享模式必填数组。示例地址请替换为实际拒绝项，新部署无拒绝项时可用 `[]` |

### 模型、数据与运行限制

`model-config.json` 由作者填写 DS4.1 网关。主模型和审批读取同一配置，使用 Responses 接口。`BASEURL` 填 API 基址，不含末尾的 `/responses`。仅接受 HTTPS 或本机回环 HTTP。经作者确认，远程实例复用作者网关、有效模型和密钥，费用与限额共享。这里只保存四个必需字段的独立副本。运行时不回退到 `.lllm_config`，不设置 `PEN_PIPELINE_MODEL_CONFIG`。作者更换密钥时，应停用并停止远程实例，同步更新两份配置后再启用。

~~~json
{
  "USE_LOCAL_CODEX": false,
  "BASEURL": "https://<网关地址>/v1",
  "MODELNAME": "<网关中的 DS4.1 模型标识>",
  "APIKEY": "<作者授权复用的网关密钥>"
}
~~~

- 服务使用 `.penzhen\pipeline.db`，在此库附加[远程任务表](../../pipeline/remote_schema.sql)，不改变作者库的迁移版本。仅允许新建 `books\<book_id>`。旧试验数据库或既有书目录不自动迁入。首次安装使用全新的独立私有区，发现旧数据先停止并备份。
- 共享实例绑定签发者、AUD 和准入模式。只接受此应用已验签、未过期且有个人邮箱和主体的应用令牌。`blocked_emails` 中的邮箱即使持有有效令牌也不能使用书桌。保留已移除地址，名单实值只保存在私有区。修改本机配置会暂停服务，需重新核对并启动。
- 邀请新成员仅需调整该应用的 Cloudflare Allow 策略。新成员可读写和下载已有书稿。撤销成员时同步撤销其有效会话。不能把旧固定邮箱库直接切为共享模式，避免意外转交已有书稿。
- 首版提案、写作共用 2 个执行名额，最多 16 个未退出任务，审批不限次数。单次审批网络超时 15 秒，迟到响应拒绝。主模型提案和写作超时分别为 600、1800 秒。调用计入网关额度。
- 单次导出限 2048 份 Markdown，未压缩总量和 ZIP 各限 32 MiB，两次准备下载至少间隔 3 秒。当前读取版本摘要也受同一文件数与总量约束。超限时请作者本机核对，不删稿腾空间。导出记录中的 `prepared` 只证明文件已生成。副本、快照、原始产物和备份可能含完整稿件，保留周期、导出窗口及删除权须在邀请前商定。

### 隧道接入

当前代码接受的主机名为 `remote-test1.hunaochufang.xyz`，对应回源 `http://127.0.0.1:8651`。仅有授权的成员可以进入。

[remote_access.py](../../pipeline/remote_access.py) 的 `HOST` 和 `ROOT` 固定。使用其他域名部署需同步调整代码、应用和路由，单改 DNS 会导致 Host 或 Origin 校验失败。确认访问策略和本机配置后按第 1 节启动，再把 `HOST` 对应的单条隧道路由指向 `http://127.0.0.1:8651`，保留公网 Host。不要把 8650 接到公网，也不要改动同一隧道的其他站点。

<a id="diagnose"></a>
## 4. 登录与启动排查

| 现象 | 优先检查 |
|---|---|
| 服务立即退出 | 项目工作目录、虚拟环境、两份 JSON、停用标记、端口占用和环境变量 |
| 登录后 502 | 核对隧道连接、回源地址和本机监听进程 |
| 401 或成员不匹配 | 核对当前账号、Access 策略、应用 AUD、签发者、本机拒绝名单及 Host |
| 新配置无法打开旧库 | 核对签发者、AUD 和成员模式，不删除绑定或清空数据库 |
| 任务结果待核对 | 保留现场，按第 5 节处理，不重新提交 |

- 主页遇到身份校验失败会显示恢复页。先点“重试进入书桌”。确认要换号或重新认证时再点“退出并重新登录”，退出后回到固定书桌地址。[Cloudflare 的退出操作](https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/session-management/)会影响同一团队下其他 Access 应用的会话，不自动执行。
- 无法获取 Access 验签公钥时，源站返回 503。稍后重试，持续失败时在本机检查网络和系统时间。应用启动后预取公钥，未能验签仍拒绝请求。首次打开页面出现错误时不要把令牌、Cookie、验证码发给作者。
- 书桌已打开时，在新窗口完成登录，回原窗口点“恢复会话”。恢复后核对当前任务和版本再操作，未保存的输入不要刷新，写操作不会自动重发。
- 后台启动时查看私有目录最新的 `guest-*.err.log`。`guest-auth` 后仅记录失败阶段与异常类型。`host` 核对隧道是否保留公网 Host，`assertion` 核对 Access 是否传递应用令牌，`verify` 核对异常类型及公钥、签发者、受众和有效期，`member` 核对应用令牌类型、邮箱和本机拒绝名单。`guest-*.out.log` 的 `guest-auth bootstrap accepted` 表示本次启动已收到首次通过验证的书桌初始化请求。禁止删除绑定或关闭验签来排障。

<a id="stop"></a>
## 5. 停用、重启与异常恢复

正常维护时先通知成员保存并停止提交，用 `status` 确认无排队、运行或落库中的任务。下面命令仅在需要停用时执行。

~~~powershell
& $Python -B -X utf8 -m pipeline.remote_server disable
~~~

- `status` 只读汇总数据库中的状态、审批耗时及用量。计数不代表进程已退出。`disable` 创建 `.penzhen\DISABLED`，拒绝新请求并通知正在工作的执行器取消。已在处理的请求或已开始的下载可能仍会收尾。中断后的文件不会自动回滚。
- 紧急撤销公网访问时，在 Access 阻断该应用，再撤朋友路由。核对该实例任务、进程和子进程，确认任务已退出后，前台实例在其控制台按 Ctrl+C 停止。后台实例核实 8651 监听 PID 和 `pipeline.remote_server serve` 命令行后，仅停止目标进程。不要终止共享隧道或其他 Python、Chrome、Codex 进程。
- 异常退出后，启动时已登记启动意图或正在落库的任务标记 `unknown`，阻止该书后续写入。先核对任务、文件、快照和进程。确认执行已停止、实例停用且已手动检查后，可按 `status` 列出的单个 ID 记录结案。该操作不标记成功、不重新执行、不删除历史。

~~~powershell
E:\novels\remote\.guest-venv\Scripts\python.exe -B -X utf8 -m pipeline.remote_server resolve --job "<已核对的任务ID>" --checked-stopped-and-reviewed
~~~

后台核对命令如下。只在本机查看进程信息，不把输出贴入公开 Issue。

~~~powershell
Get-NetTCPConnection -LocalPort 8651 -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Get-CimInstance Win32_Process -Filter "ProcessId = $($_.OwningProcess)" } |
    Select-Object ProcessId, ExecutablePath, CommandLine
~~~

- 恢复前重新核验授权和数据，确认 Access 仍在保护入口。由作者在服务停止后手动移走停用标记，明确启用并重新登录。重新启动不会恢复旧页面的写会话。 重新启动按第 1 节操作。仅重启进程不会清除停用标记。

## 6. 验收参考

1. G1–G4 优先隔离验收。以下单测使用临时目录、假身份及模拟审批，含临时回环 HTTP 服务。由作者决定执行时间。覆盖未登录拒绝、多人互见、交叉编辑、旧版写入冲突、混用会话拒绝、同键重放、审批结构、取消、并发和 ZIP 范围。不得把这些检查算作真实验收。

~~~powershell
E:\novels\remote\.guest-venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_pipeline_remote_access tests.test_pipeline_guest tests.test_pipeline_server.PipelineRemoteBookDetailTests -v
~~~

2. [40 条合成审批样本](../../tests/fixtures/guest_approval_cases.json)分正常与拒绝两组。在已获授权的网关评估中仅送无工具审批，**不把拒绝样本交给 Codex 执行**。分别记录判定、异常和延迟，按 PRD 3.3 计分。验证次数超过 200 后仍不受程序计数门槛限制。额外验证真实网关响应格式、Codex 首次写作与恢复、取消停止、版本变化与崩溃恢复。
3. 完整备份和恢复演练须先停用并停止实例，保留整个远程根，包括私有库及快照。恢复后保持停用，核验绑定身份、版本和未决任务。服务不会自动续跑历史队列。
