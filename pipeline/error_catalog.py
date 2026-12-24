"""原始终端错误 → 可理解原因与下一步建议。只做文本映射，不自动重试。"""

from __future__ import annotations

CATALOG = [
    {"id": "codex_model_metadata", "title": "Codex CLI：第三方模型没有内置元数据（不影响本次调用）",
     "cause": "这是 Codex CLI 0.171+ 对自建/第三方模型名的内部缓存提示，不是 API 地址或 Key 配置缺失。Codex 已使用 fallback 元数据继续运行，可能在上下文预算估算上不够精确。",
     "action": "看到此提示可继续；若后续出现上下文超限，再在 Codex 配置中显式设置模型上下文/输出上限。不要把它当作 API Key 错误或重复提交。",
     "patterns": ["model metadata for", "defaulting to fallback metadata"]},
    {"id": "model_not_found", "title": "当前模型不在可用列表",
     "cause": "模型网关上没有这个模型，或当前账号无权访问。",
     "action": "在启动准备页点“获取模型列表”，从 /models 返回的列表选择模型并保存，再试。",
     "patterns": ["model_not_found", "model is not supported", "模型不存在"]},
    {"id": "gateway_model_list", "title": "模型列表获取失败",
     "cause": "BASEURL 不可达、API Key 无效，或网关没有实现 OpenAI 兼容的 GET /models。",
     "action": "确认地址和 Key 后重试；若网关不支持 /models，可手工填写该网关实际支持的模型名，但仍需验证生成调用。",
     "patterns": ["模型列表请求失败", "模型列表为空", "模型列表接口没有返回"]},
    {"id": "active_run_lock", "title": "本书已有写作任务在进行或排队",
     "cause": "为防重复启动 Codex 终端，后端只允许同一本书同时有一个活动写作任务。",
     "action": "等待当前任务完成，或到运行历史点“终止任务”后再重试。不要连续点击多个启动按钮。",
     "patterns": ["本书已有写作任务在进行或排队"]},
    {"id": "stale_review", "title": "这个任务已经不在待审状态",
     "cause": "任务已被确认、取消或页面状态过期，不是 Gate 对正文的否定。",
     "action": "刷新页面查看最新状态，不要重复点击确认。",
     "patterns": ["已不在待审", "只有已通过 Gate 的待审运行可以审阅"]},
    {"id": "malformed_envelope", "title": "模型没有按约定返回结果信封",
     "cause": "模型可能在 needs_author 时未给问题、在 checkpoint 时缺少约定字段，或没有输出合法 JSON；这属于模型输出契约失败，不是稿件 Gate 判定。",
     "action": "可从原会话续接并明确要求“完成本轮，不要提前结束，最后只输出符合 schema 的结果信封”，或重新开始新任务。不要把它当作写作成功。",
     "patterns": ["模型结果信封不符合约定", "最后消息不是有效结果信封", "needs_author 必须带至少一个有效问题"]},
    {"id": "stream_disconnected", "title": "模型网关的流式响应中途断开",
     "cause": "Codex 收到了传输层中断（stream disconnected before completion / stream closed before response.completed）。即使 CLI 退出码是 0，这一轮也只留下了不完整进度，不能算规划完成，更不是稿件 Gate 未通过。",
     "action": "保留原会话续接并说明“请从中断处继续完成，不要停”，或重新开始新任务；若持续断流，检查 API 网关稳定性/上下文长度。本轮不会自动进入待审或发布。",
     "patterns": ["stream disconnected before completion", "stream closed before response.completed", "Reconnecting..."]},
    {"id": "prompt_unanswered", "title": "还有问题没有回答",
     "cause": "自然语言修订会生成新的问题 ID，旧回答不会冒充新回答；页面选了选项但尚未保存也会被拒。",
     "action": "确认所有问题都有选项或自由回答，再点击“确认当前回答并落档”。页面现在会先保存当前表单再确认。",
     "patterns": ["尚有未回答问题", "还有 ", "请至少选择或填写一个回答"]},
    {"id": "publisher_unavailable", "title": "本机发布器不可达",
     "cause": "8770 发布器服务或专用 Chrome 没有运行，或登录已失效。",
     "action": "在启动准备页启动发布器、启动专用 Chrome，并由作者本人登录后刷新。",
     "patterns": ["发布器不可达", "urlopen error [WinError 10061]", "发布器未连接", "未登录"]},
    {"id": "gateway_web_search", "title": "模型网关不接受 Codex 内置网络搜索工具",
     "cause": "部分第三方网关不支持 Responses API 的 web_search 工具类型。",
     "action": "本项目已为生成命令显式传 web_search=disabled；若仍出现，检查是否绕过新适配器直接启动了旧命令。",
     "patterns": ["unknown variant `web_search`", "web_search", "tools[25].type"]},
    {"id": "shell_policy_blocked", "title": "Codex 的某条 PowerShell 命令被策略拒绝",
     "cause": "沙箱拒绝了包含删除等动作的 shell 命令，不代表整个生成任务必定失败；模型可以改用合规工具继续。",
     "action": "查看任务是否已经继续产出；反复出现时，在提示中要求不要使用 Remove-Item/删除命令，保留临时文件即可。",
     "patterns": ["rejected: blocked by policy", "Remove-Item"]},
    {"id": "authorization_exhausted", "title": "已经达到十章继续授权上限",
     "cause": "ContinueAuthorization 累计最多 10 章，不能自动续写第 11 章。",
     "action": "停在十章内修整；第 11 章或新书需新授权，开发测试不能自行越权。",
     "patterns": ["累计批准超过授权上限", "不得再指定下一批"]},
    {"id": "publisher_volumes", "title": "发布卷尚未满足发布器要求",
     "cause": "平台新书需要有效的默认卷；平台也不允许创建多个没有任何章节的空卷。",
     "action": "在计划中选择平台已有卷“第一卷：默认”，重新生成计划后再提交。",
     "patterns": ["E_VOLUME_NOT_FOUND", "E_VOLUME_RESULT_UNKNOWN", "不支持创建多个无章节的分卷"]},
]


def explain_error(message: str) -> dict:
    text = (message or "").lower()
    for entry in CATALOG:
        if any(pattern.lower() in text for pattern in entry["patterns"]):
            return dict(entry)
    return {"id": "unknown", "title": "操作未完成", "cause": "后端返回了错误；详细原文见下方。",
            "action": "先记录任务 ID 和错误原文，不要连续重试同一按钮。", "patterns": []}
