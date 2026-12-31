"""朋友端控制台只接收真实事件的类型与数字，不转发命令、路径或模型原文。"""

import json
import threading
import time
from collections import deque

from .store import now


def event_text(event):
    kind = event.get("type")
    if kind not in ("item.started", "item.completed"):
        return {
            "thread.started": "已建立 Codex 会话",
            "turn.started": "模型开始生成",
            "turn.completed": "本轮生成结束",
            "turn.failed": "本轮生成失败",
            "error": "CLI 报告错误",
            "stream.error": "输出连接异常",
        }.get(kind)
    item = event.get("item") or {}
    name = {
        "agent_message": "模型回复",
        "command_execution": "执行工作区命令",
        "file_change": "更新工作区文件",
        "mcp_tool_call": "调用工具",
        "error": "CLI 运行提示",
        "todo_list": "更新任务清单",
    }.get(item.get("type"))
    if not name:
        return None
    if kind == "item.started":
        return "… " + name
    if item.get("type") == "command_execution" and type(item.get("exit_code")) is int:
        return f"{name}结束 · 退出码 {item['exit_code']}"
    if item.get("type") == "file_change" and isinstance(item.get("changes"), list):
        return f"更新 {len(item['changes'])} 个文件"
    return "✓ " + name


class JobProgress:
    def __init__(self):
        self.lock = threading.Lock()
        self.start = time.monotonic()
        self.lines = deque(maxlen=100)
        self.tokens = self.first = None
        self.log("已加入队列")

    def elapsed(self):
        return int((time.monotonic() - self.start) * 1000)

    def log(self, message):
        with self.lock:
            self.lines.append(f"{now()[11:19]}  {message}")

    def event(self, event):
        if self.first is None:
            self.first = self.elapsed()
        text = event_text(event)
        if text:
            self.log(text)

    def snapshot(self):
        with self.lock:
            return {
                "elapsed_ms": self.elapsed(),
                "first_event_ms": self.first,
                "tokens": self.tokens,
                "lines": list(self.lines),
            }

    def finish(self, store, identifier):
        data = self.snapshot()
        with store.transaction() as db:
            db.execute(
                "INSERT INTO guest_progress VALUES(?,?,?,?,?)",
                (
                    identifier,
                    data["elapsed_ms"],
                    data["first_event_ms"],
                    data["tokens"],
                    json.dumps(data["lines"], ensure_ascii=False),
                ),
            )


def progress(jobs, job):
    if not job:
        return None
    identifier = job["id"]
    if identifier in jobs.progress:
        return jobs.progress[identifier].snapshot()
    with jobs.store.transaction() as db:
        record = db.execute("SELECT * FROM guest_progress WHERE job_id=?", (identifier,)).fetchone()
    if not record:
        return None
    return {
        "elapsed_ms": record["elapsed_ms"],
        "first_event_ms": record["first_event_ms"],
        "tokens": record["tokens"],
        "lines": json.loads(record["lines"]),
    }
