# 2026-12-24 手动试跑修复记录

> 本文是历史试跑记录；其中“旧市场完整 UI 迁移后置”等状态已被 2026-12-28 的原生市场工作台融合更新，当前状态见 [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)。

## 试跑中确认的根因

- 确认按钮只调用 confirm，未先把页面里尚未保存的当前答案提交；自然语言修订后问题 ID 已换新，所以后端看到零回答。
- `run-7aeef7…` 的 last.json 为 `outcome=needs_author, questions=[]`，模型停在“正在读取规划流程”。信封契约要求 needs_author 必须提供至少一个问题，因此归为 check_failed；旧 UI 没有续接/重启入口，造成卡死。
- 本地目录选择没有到达后端的 pick-directory 请求，静态 JS 有缓存旧脚本风险；已加 no-store，真实点击仍待复验。
- 模型元数据提示来自 Codex CLI：第三方模型名不在内置目录，使用 fallback；不是缺少 URL/Key。

## 已改且当前 8650 提供

- 确认/推荐按钮先保存当前表单回答，再确认；空问题明确列出。
- check_failed/cancelled 支持有界续接同会话和重启，默认提示要求完整输出结果信封；后端仍防并行活动任务。
- 详情页检查书目录：目录缺失标记 directory_missing、可回书桌；修改检测用内容哈希快照，提供恢复或保持现状。私有快照在 `db/workspace-snapshots`，不入 git。旧书此前无快照，已删目录不能恢复。
- `POST /setup/models` 实际调用网关 `/models`（实测返回 3 个），前端提供获取列表 + 下拉建议。
- 每个主要设定旁增加定向修改输入；提交时带当前值/要求和 `field_edits`。自然语言修订框已移到问题确认按钮上方。
- 错误弹窗居中且须确认，后端错误目录 12 条映射；元数据 warning 降为信息行。
- 控制台默认折叠，头部显示最后命令；改为布局内固定区域，不遮挡上方内容。
- 系统诊断新增只读性能面板：API 频次/错误/均延/P95/max，写作模式次数/失败/耗时/状态，发布器操作次数/失败/耗时。
- GitHub：origin、Issue/PR 模板、CI、侧栏链接已本地配置；**未 push**。
- `.gitignore` 排除 pipeline-artifacts、codex-home、workspace-snapshots 等真实运行数据。秘密扫描仅确认当前跟踪树无高置信 token 样命中、历史无 .lllm_config/.env/pipeline.db 文件名；不能替代专业历史扫描。

## 验证

- 离线隔离：快照初始化→修改检测→恢复→整目录删除→恢复通过；API models 真实返回三模型；无头 Chrome 启动页与系统诊断无 JS 错误、指标渲染 12 行。
- 全量定向测试 **123 项通过**；新增文件完整性/指标聚合 2 项正式测试通过（合计 125）；schema=11；当前 8650 已重启加载新代码；8770/9222 当时离线。
- 2026-12-24 10:56 无头 Chrome 真实页面走查：打开新书显示 16 个定向修改输入框、v3 草稿；点确认未答题时弹居中“还有问题没有回答”对话框，未写入；首次打开创建 `initial-baseline` 快照。旧书《重生了…》因目录不存在弹“本地书稿目录被删除”，保持删除后回书桌且库状态为 `directory_missing`；该书无旧快照不能恢复。此次仍没有发起模型/平台写操作。
- 2026-12-24 11:00 隔离副本端到端确认测试：v3 草稿逐题点 7 个推荐后直接点“确认当前回答并落档”，无需另点保存，页面显示 v4 · 已确认，临时库 v4 confirmed；无错误弹窗、无 JS 错误。此次只改 `.local-tools/ui-confirm-smoke.db`，临时 8652 已关，生产 v3 仍保留给作者本人测试。
- 新增 `field_edits` 单测：当前设定值 + 作者定向要求进入提示词并记入 revision_history；全量原 125 项 + 本项共 **126**（本项定向 13 项通过）。
- 首输出埋点：适配器记录首条有效 Codex JSON 事件与首条 agent_message 完成时间，schema 12；旧运行空值，不拿 mtime 替代。
- 过期 Brief 保护：自然语言修订使 v2 已确认变 superseded 后，旧 check_failed 运行不得续接/重启。前端校验 latest_proposal.id == run.proposal_id 且 confirmed；后端 followup 也拒绝过期依据（实测 HTTP 409）。旧错误文案“最后消息不是有效结果信封”识别为信封问题，不再显示为稿件 Gate 失败。writing 15 项通过。
- 2026-12-24 11:59 UI 反馈：配置网关三输入框/下拉统一高度与选择控件，模型列表自动加载 3 项；已确认开书建议下方新增“进入创作并启动开书规划 / 先进入创作页”；导航拆为 03 创作、04 审稿（只留功能说明，不做假审稿）、05 发布资料、06 系统诊断；侧栏 GitHub 链接改用官方 Octicons mark 内联 SVG。
- GitHub：安全扫描拟提交的 538 个文件/7.59 MB，无运行日志/数据库/配置；两处 token 样式命中经确认仅为测试假值与环境变量名。历史 32 个提交无禁用文件名与高置信 token。分支 `master` 改 `main`，提交 `656b588` 并成功 push 至 origin/main；仓库初始为空，无其它分支/冲突。推送使用 IPv4 resolve 绕过本机 IPv6 超时。
- 确认摘要来源更正：已确认开书简报现在显示本版实际使用的现状报告标题、报告期、SHA-256 前缀；未使用参考时才写纯作者想法路径，不再硬编码“市场情报引用：无”。
- 13:35 试跑修正：规划输入框移到操作按钮上方；check_failed 中“模型信封无效”不再显示为 Gate 阻断，标签为“未完成·模型未收尾”。模型连续两次只返回 needs_author 空问题后，UI 推荐“重新开始新任务（清空旧会话）”，新任务携带作者之前实际回复作为 author_guidance；续接默认提示也带此前回复并要求无问题不得停问。无头 Chrome 验证提示/按钮顺序/默认内容正常，无 JS 错误；writing/server 21 项测试通过。
- 14:03 目录选择器真正根因：外层 `runExclusive` 先把按钮本身 disabled，`chooseBookParent` 又检查 `button.disabled` 直接 return，导致永不发请求。移除重复检查后，真实浏览器点击出现 Windows 系统目录框“选择书本存放位置（父目录）”，自动关闭后按钮恢复、POST pick-directory 计数 1 错误 0。不是缓存问题。
- 16:45 规划假阻断：`run-2951…` 返回合法 `outcome=no_change`（文件已齐、无需修改），旧映射漏了该值，错误落入 check_failed；`no_change` 已改为进入 Gate。用正式 reopen+evaluate 复验真实产物，Gate pass，恢复为 awaiting_review，artifact_version_id 已写。UI 加：控制台滚上后不强制回底；运行中控制台显示“终止任务”调用写作取消；一键启动缺失环境（顺序，不强依赖并行）；本地保存/恢复最近环境任务进度条。并行多进度条与环境任务取消、阶段反馈/子 agent 仍未完成。
- 17:xx 环境任务补全：SetupActionManager 记录每个任务自己创建的 Popen，POST `/setup/jobs/{id}/cancel` 终止该进程树并标 cancelled；前端进度条有“终止环境任务”。`_run` 改 Popen+communicate，继续兼容原动作。一键启动仍是顺序，不是并行多进度条；阶段反馈/子 agent 未做。environment/server 10 项通过。
- 17:xx（新 goal）：一键启动接入 runExclusive，执行时禁用其余主按钮。新增审稿初版：从运行历史“待你审阅”进入；规划 run 显示设定/大纲，drafting run 显示本批正文；可填写修改意见退回或通过（规划授权1–3章；正文批通过并继续下一批，十章边界保持）。实测最新 drafting `run-74a447…` awaiting_review 显示第1–3章3个文件及“通过本批并继续第4–6章”。新增只读市场风向/平台雷达报告页（`/market/reports`，实测9份报告），不调用生成/采集。server 6 项通过，JS 语法通过。
- 17:23 市场风向生成能力并入：新后端仅代理到本机正在运行的旧市场工作台 `127.0.0.1:8642`；`POST /market/generate` 触发旧任务，`GET /market/legacy-state` 只读任务进度，新页按钮轮询并在完成后重载报告。未重写采集器，未实际触发新市场生成测试。旧服务可用，旧任务20 done；新端点实测报告9份、代理可用。server相关7项通过。
- 18:xx 审阅/选书/Markdown：默认只显示目标批次正文（4–6章3文件，不再混前3章），可勾选显示全部；已通过批次旁有“二次修改”按钮进入仅查看态，按钮和意见框禁用；顶栏书本下拉在所有书相关页面可见，选书后打开当前 view；hash 路由 `#/books/<id>/<view>`、`#/<view>` 支持刷新/popstate；Markdown 渲染用于正文及市场报告。选中正文出现“引用文本”浮钮，点击把原文文件路径/字符范围和引用内容追加到修改意见框（修复按钮 mouseup 清空 pendingQuote 的事件顺序问题）。浏览器实测通过，无 JS 错误。用户已在市场页实际触发旧市场任务 #29。
- 2026-12-25 10:xx 引用块重做：不再往 textarea 拼接引用；引用作为独立块（摘要默认折叠，展开整段可编辑/移除）存入 `reviewQuotes`，提交时由 `composeReviewReason()` 合成，保留文件路径/原文字符区间/原文。新增统一撤销栈覆盖输入与引用（Ctrl+Z / Ctrl+Y），自动增高并在加入引用后聚焦滚动。修了引用浮钮垂直超出视口；浮钮改用选区最后一行的右边缘定位。审阅页顶栏按钮变“返回审稿列表”，点击清空当前审阅并显示审稿列表；历史标题/状态/二次修改左对齐。返修审阅包根据 run 开始前最近快照生成两栏红色/绿色行级 diff（实测3章共151/155/137行）。新增 [审阅双轨与旧市场工作台完整融合 PRD](../pipeline/PRD_REVIEW_SCOPES_AND_MARKET_WORKBENCH.md)：局部/全局审稿与旧市场完整UI迁移列为后置，不冒充完成。无头 Chrome 验证通过，无 JS 错误。
- 2026-12-25 12:xx 用户复核后的修正：引用改为 contenteditable 主输入框内联 token，按最后光标位置插入（实测 A[引用]中间B）、预览仅摘要；双击 token 打开“整段引用编辑”弹窗保存，删除为整块。撤销/重做覆盖引用与文字，引用 token 后编辑器最小高度 140→164。左右 diff 栏跨栏选区会被清除，不能同时选中两栏。运行历史状态并入标题（如“正文第4、5、6章 · 待你审阅”），不再是右侧独立列。最新生产已推进到第7–9章 awaiting_review；4–6已通过，二次查看只读。审阅双轨/全局单实例与旧市场完整UI仅 PRD，未实现。
- 2026-12-25 12:xx 续：审稿列表页点击“返回审稿列表”始终留在审稿列表（之前无 run 时误回书桌）。书桌把 directory_missing 书移入独立“废弃区”，生产区不再展示；实测生产1本、废弃1本。内容引用在 contenteditable 内按光标插入，非独立卡片；引用 token 可双击整段编辑、整块删除；Ctrl+Z/Y 可撤销重做。双栏 diff 跨左右选区会被清除，左右独立。
- 2026-12-25 17:xx 新反馈：审稿列表左侧“标题·状态”、右侧动作按钮（待审稿/二次修改）；在审稿详情再次点左侧“审稿”回列表；已通过规划也放入审稿列表可只读看设定/人物卡/大纲。新增评审范围扩展、十章上限调整、监督续写、设定/人物卡编辑等后置 PRD；新增 [发布工作台融合 PRD](../pipeline/PRD_PUBLISHER_INTEGRATION.md)（未安装 GitHub 下载/已安装拉起/仅共享当前书），这些尚未实现。
- 2026-12-25 17:xx 续写解限：这10章限制来自本地 ContinueAuthorization，不是平台/发布 Gate。已实现仅写作书在最新 approved 正文后“继续生成第 N+1..N+3章”按钮与 `POST /writing-runs/{id}/continue-next`；新授权 start_chapter=最后章+1、max_total=1000、max_batch=3，仍记录事件且不自动循环。发布启用书仍按10章转发布资料，拒绝超10。副本实测第10章后生成 queued 的 [11,12,13] 与 start_chapter11 授权。当前生产书已开启发布，所以不显示仅写作续写按钮。全局审稿/自动续写监督 agent/设定人物编辑仍未实现。
- 2026-12-25 18:xx 进一步简化：取消发布开关与续写上限的绑定，所有书都可在已批准批次后出现“继续生成第 N+1..N+3章”；发布门槛改为仅在生成发布资料时检查前10章均已批准且≥20000字，提示更明确。新增 [二次审阅完善与自由续写 PRD](../pipeline/PRD_REVIEW_ITERATION_AND_UNLIMITED_WRITING.md)，记录已完成的审阅交互与仍待实现的大纲/细纲版本化编辑、人物卡直接编辑、审阅双轨、监督 agent。
- 隔离副本用真实模型重试（不改生产书）：新会话带 `author_guidance` 第一次 blocked，事件显示 WindowsApps `rg.exe` alias 的命名管道被沙箱拒绝。已在 `CodexRuntime.child_environment` 前置 Codex 自带可用 `rg.exe` 目录到 PATH，运行时测试通过。重试跑 70+ 秒并读 22 次约束后仍 checkpoint；事件明确为 `Reconnecting... 1/5 (stream disconnected before completion: stream closed before response.completed)`，网关流中途断开。已修：有顶层传输错误时状态记 interrupted、不进入 Gate、不覆盖错误；新增错误映射与“已中断·模型流断开”标签/默认续接提示。writing/adapter/console 34 项通过。该两次副本调用消耗了真实模型额度，仅副本库与副本书目录。
- 真实新发布器创建/计划/批次与公网沙箱/认证仍未验证或未实现；首条 Codex 事件/首条 agent_message 耗时已在 schema12 记录（真实两次规划已有 0.235/0.422 秒首事件与 10.563/6.281 秒首 agent_message 数据），面板聚合仍待新运行更新后显示。
