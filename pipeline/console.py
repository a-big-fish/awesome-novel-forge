"""把 Codex/发布器的运行日志整理成 Web 下方任务控制台可读行。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def _safe(text: Any, limit: int = 900) -> str:
    value = str(text or "").strip()
    value = re.sub(r"(?i)(api[_-]?key|token|authorization|secret)\s*[:=]\s*[^\s,;]+", r"\1=<redacted>", value)
    value = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}", "<redacted>", value)
    return value if len(value) <= limit else value[:limit] + "…"


def _lines_from_event(event: dict[str, Any]) -> tuple[str, str] | None:
    kind = event.get("type")
    if kind == "thread.started":
        return ("system", f"会话已建立：{_safe(event.get('thread_id'), 80)}")
    if kind in {"turn.started", "turn.completed"}:
        return ("system", "开始模型生成…" if kind == "turn.started" else "模型回复结束")
    if kind in {"item.started", "item.completed"}:
        item = event.get("item") or {}
        itype = item.get("type")
        prefix = "…" if kind == "item.started" else "✓"
        if itype == "command_execution":
            command = "$ " + _safe(item.get("command"), 800)
            output = _safe(item.get("aggregated_output"), 1200)
            code = item.get("exit_code")
            text = f"{prefix} {command}"
            if output: text += f"\n  {output}"
            if code is not None: text += f"\n  exit={code}"
            return ("command", text)
        if itype == "agent_message":
            return ("agent", f"{prefix} 模型输出：{_safe(item.get('text'), 700)}")
        if itype == "file_change":
            changes = item.get("changes") or []
            names = [c.get("path") or c.get("file") or str(c) for c in changes if isinstance(c, dict)]
            return ("file", f"{prefix} 文件变更：{'、'.join(_safe(n, 180) for n in names) or '见运行产物'}")
        if itype == "error":
            if "model metadata for" in str(item.get("message") or "").lower():
                return ("info", "Codex CLI 提示：该自定义模型不在内置元数据目录，使用回退元数据继续；不是 API 配置失败。")
            return ("error", f"运行提示：{_safe(item.get('message'), 800)}")
        if itype == "mcp_tool_call":
            return ("tool", f"{prefix} 工具调用：{_safe(item.get('tool') or item.get('server'), 160)}")
    if kind == "error":
        return ("error", _safe(event.get("message"), 800))
    return None


def read_console(events_path: Path, stderr_path: Path | None = None, *, limit: int = 120) -> dict[str, Any]:
    path = Path(events_path)
    if not path.is_file():
        if stderr_path and stderr_path.is_file():
            tail = _safe(stderr_path.read_text(encoding="utf-8", errors="replace")[-2400:], 2200)
            return {"exists": True, "lines": [{"kind": "stderr", "text": tail}] if tail else [], "truncated": False}
        return {"exists": False, "lines": [], "truncated": False}
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"exists": False, "lines": [], "truncated": False}
    # 0.5 秒轮询时避免反复解析巨量日志；本地控制台只看最后 400 行。
    raw = raw[-400:]
    lines = []
    for line in raw:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        normalized = _lines_from_event(event) if isinstance(event, dict) else None
        if normalized:
            lines.append({"kind": normalized[0], "text": normalized[1]})
    return {"exists": True, "lines": lines[-limit:], "truncated": len(lines) > limit}
