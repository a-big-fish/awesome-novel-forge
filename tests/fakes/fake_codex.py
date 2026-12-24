"""测试用假 Codex CLI：只模拟 JSONL 协议、进程行为与最后消息，不调用模型。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    output: Path | None = None
    for index, value in enumerate(args):
        if value in {"--output-last-message", "-o"}:
            output = Path(args[index + 1])
    prompt = sys.stdin.read()
    resumed = "resume" in args

    def emit(value: dict):
        print(json.dumps(value, ensure_ascii=False), flush=True)

    emit({"type": "thread.started", "thread_id": "thread-resumed" if resumed else "thread-normal"})
    emit({"type": "item.started", "item": {"type": "command_execution", "command": "node --version"}})
    emit({"type": "turn.started"})
    if "SLOW" in prompt:
        emit({"type": "item.completed", "item": {"type": "agent_message", "text": "working"}})
        time.sleep(30)
        return 0
    if "FAIL" in prompt:
        print("fake failure detail", file=sys.stderr, flush=True)
        return 7
    if "NONJSON" in prompt:
        print("a non-json line", flush=True)
    if "NO_LAST" in prompt:
        return 0
    if output is not None and output.parent.is_dir():
        if "NEEDS_AUTHOR" in prompt:
            payload = {
                "outcome": "needs_author",
                "summary": "需要确认写法",
                "questions": [{"id": "q1", "text": "用第一人称吗？", "options": ["是", "否"]}],
                "requested_transition": "none",
            }
        else:
            payload = {
                "outcome": "checkpoint",
                "summary": "仅模拟运行，不代表完成真实任务",
                "questions": [],
                "requested_transition": "none",
            }
        text = json.dumps(payload, ensure_ascii=False)
        output.write_text(text, encoding="utf-8")
        emit({"type": "item.completed", "item": {"type": "agent_message", "text": text}})
    emit({"type": "turn.completed", "usage": {"input_tokens": 12, "output_tokens": 3}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
