"""写作侧的独立 Codex CLI 执行适配器。

只封装真实进程、JSONL、最后消息、token、超时与取消；不理解书稿、不替上层
重试有副作用的写作任务，也不读取或修改市场模块。默认不启用绕过沙箱的参数。

恢复历史会话时使用显式 session id（不使用 `--last`）。CLI 的 `exec resume`
不提供 `-C/--sandbox` 开关，所以调用方必须保持原项目目录及原权限；适配器不
会为 resumed run 拼接这两个不支持的参数。
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .process_utils import terminate_process_tree

EventCallback = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class CodexRunRequest:
    prompt: str
    cwd: Path
    last_message_path: Path
    events_path: Path | None = None
    stderr_path: Path | None = None
    output_schema_path: Path | None = None
    sandbox: str = "workspace-write"
    network_access: bool = False
    timeout_seconds: float = 1800.0
    resume_session_id: str | None = None
    extra_args: tuple[str, ...] = ()
    env: Mapping[str, str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ValueError("prompt 不能为空")
        if self.sandbox not in {"read-only", "workspace-write"}:
            raise ValueError("sandbox 只允许 read-only 或 workspace-write")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds 必须大于 0")
        if self.resume_session_id is not None and not str(self.resume_session_id).strip():
            raise ValueError("resume_session_id 不能为空字符串")


@dataclass
class CodexRunOutcome:
    state: str
    returncode: int | None
    session_id: str | None
    tokens: int
    last_message_path: Path
    events_path: Path
    stderr_path: Path
    last_message: str | None = None
    error: str | None = None
    elapsed_seconds: float = 0.0
    event_count: int = 0
    ignored_event_lines: int = 0
    resumed: bool = False
    truncated_event: dict[str, Any] | None = None
    first_event_seconds: float | None = None
    first_agent_message_seconds: float | None = None
    _event_callback: EventCallback | None = field(default=None, repr=False, compare=False)

    @property
    def ok(self) -> bool:
        return self.state == "succeeded"

    @property
    def envelope(self) -> dict[str, Any] | None:
        """仅在最后消息确实是任务信封对象时原样解析，不做业务完成判定。"""

        if not self.last_message:
            return None
        try:
            value = json.loads(self.last_message)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None


def _tail(path: Path, limit: int = 4000) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:].strip()


def _walk_usage(value: Any, current: int = 0) -> int:
    tokens = current
    if isinstance(value, dict):
        usage = value.get("total_token_usage") or value.get("usage") or {}
        if isinstance(usage, dict):
            total = usage.get("total_tokens")
            if total is None and ("input_tokens" in usage or "output_tokens" in usage):
                total = (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0)
            try:
                tokens = max(tokens, int(total or 0))
            except (TypeError, ValueError):
                pass
        for child in value.values():
            tokens = _walk_usage(child, tokens)
    elif isinstance(value, list):
        for child in value:
            tokens = _walk_usage(child, tokens)
    return tokens


def _session_from_event(value: dict[str, Any]) -> str | None:
    event_type = value.get("type")
    if event_type == "thread.started":
        thread_id = value.get("thread_id")
        return str(thread_id) if thread_id else None
    for key in ("thread_id", "session_id"):
        found = value.get(key)
        if isinstance(found, str) and found:
            return found
    return None


class CodexExecAdapter:
    """用参数数组启动 Codex；调用方负责业务策略、授权和重试边界。"""

    def __init__(self, codex_command: Sequence[str] = ("codex",), *, require_gateway_args: bool = True):
        command = tuple(str(item) for item in codex_command)
        if not command:
            raise ValueError("codex_command 不能为空")
        self.codex_command = command
        self.require_gateway_args = require_gateway_args

    def _require_gateway_args(self, request: CodexRunRequest) -> None:
        """生产启动门：没有显式参数禁用用户配置/官方账号就拒绝启动。"""
        if not self.require_gateway_args:
            return
        args = request.extra_args
        required = (
            "--ignore-user-config", "--model", 'model_provider="novel_creator"',
            'model_providers.novel_creator.wire_api="responses"',
            "model_providers.novel_creator.requires_openai_auth=false",
        )
        if any(item not in args for item in required):
            raise ValueError("拒绝启动生成 CLI：缺少强制项目模型网关参数，不回退官方 ChatGPT 账号")

    def build_command(self, request: CodexRunRequest) -> list[str]:
        workdir = Path(request.cwd).resolve()
        last_path = str(Path(request.last_message_path).resolve())
        if request.resume_session_id:
            command = [
                *self.codex_command,
                "exec",
                "resume",
                *request.extra_args,
                "-c",
                'web_search="disabled"',
                "-c",
                f'sandbox_mode="{request.sandbox}"',
                "-c",
                'windows.sandbox="unelevated"',
                "--json",
                "--skip-git-repo-check",
                "--output-last-message",
                last_path,
            ]
            if request.output_schema_path:
                command += ["--output-schema", str(Path(request.output_schema_path).resolve())]
            command += [request.resume_session_id, "-"]
            return command
        command = [
            *self.codex_command,
            "exec",
            *request.extra_args,
            "--json",
            "--sandbox",
            request.sandbox,
            "-c",
            f"sandbox_workspace_write.network_access={'true' if request.network_access else 'false'}",
            "-c",
            'web_search="disabled"',
            "-c",
            'windows.sandbox="unelevated"',
            "--skip-git-repo-check",
            "-C",
            str(workdir),
            "--output-last-message",
            last_path,
        ]
        if request.output_schema_path:
            command += ["--output-schema", str(Path(request.output_schema_path).resolve())]
        command.append("-")
        return command

    def preflight(self, request: CodexRunRequest) -> list[str]:
        self._require_gateway_args(request)
        cwd = Path(request.cwd)
        if not cwd.is_dir():
            raise ValueError(f"工作目录不存在：{cwd}")
        if request.output_schema_path and not Path(request.output_schema_path).is_file():
            raise ValueError("output_schema_path 不存在")
        for path in (request.last_message_path, request.events_path, request.stderr_path):
            if path is not None:
                Path(path).parent.mkdir(parents=True, exist_ok=True)
        return self.build_command(request)

    def run(
        self,
        request: CodexRunRequest,
        *,
        cancel_event: threading.Event | None = None,
        on_event: EventCallback | None = None,
        launch_guard=None,
    ) -> CodexRunOutcome:
        command = self.preflight(request)
        last_path = Path(request.last_message_path).resolve()
        events_path = (
            Path(request.events_path).resolve()
            if request.events_path
            else last_path.with_name(last_path.name + ".events.jsonl")
        )
        stderr_path = (
            Path(request.stderr_path).resolve()
            if request.stderr_path
            else last_path.with_name(last_path.name + ".stderr.log")
        )
        # 旧 last message 不得冒充本轮结果。
        for old in (last_path, events_path, stderr_path):
            try:
                old.unlink()
            except FileNotFoundError:
                pass
        env = dict(os.environ if request.env is None else request.env)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        started = time.monotonic()
        outcome = CodexRunOutcome(
            state="failed",
            returncode=None,
            session_id=None,
            tokens=0,
            last_message_path=last_path,
            events_path=events_path,
            stderr_path=stderr_path,
            resumed=bool(request.resume_session_id),
        )
        try:
            with launch_guard() if launch_guard else nullcontext():
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    cwd=str(Path(request.cwd).resolve()),
                    env=env,
                )
        except OSError as exc:
            outcome.state = "launch_error"
            outcome.error = f"Codex 启动失败：{exc}"
            outcome.elapsed_seconds = round(time.monotonic() - started, 3)
            return outcome

        def feed_stdin() -> None:
            try:
                assert process.stdin is not None
                process.stdin.write(request.prompt)
                process.stdin.flush()
            except (OSError, BrokenPipeError):
                pass
            finally:
                try:
                    if process.stdin is not None:
                        process.stdin.close()
                except OSError:
                    pass

        def consume_stdout() -> None:
            assert process.stdout is not None
            with events_path.open("w", encoding="utf-8", errors="replace", newline="\n") as raw:
                for line in process.stdout:
                    raw.write(line)
                    raw.flush()
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        event = json.loads(stripped)
                    except json.JSONDecodeError:
                        outcome.ignored_event_lines += 1
                        outcome.truncated_event = {"line": stripped[:500]}
                        continue
                    if not isinstance(event, dict):
                        outcome.ignored_event_lines += 1
                        continue
                    outcome.event_count += 1
                    if outcome.first_event_seconds is None:
                        outcome.first_event_seconds = round(time.monotonic() - started, 3)
                    if (event.get("item") or {}).get("type") == "agent_message" and outcome.first_agent_message_seconds is None:
                        outcome.first_agent_message_seconds = round(time.monotonic() - started, 3)
                    session = _session_from_event(event)
                    if session and not outcome.session_id:
                        outcome.session_id = session
                    outcome.tokens = _walk_usage(event, outcome.tokens)
                    if on_event is not None:
                        try:
                            on_event(event)
                        except Exception:
                            # 观察回调失败不能杀死已启动的写入进程。
                            outcome.truncated_event = {"callback_error": True}
                    if event.get("type") in {"error", "turn.failed", "stream.error"} and not outcome.error:
                        detail = event.get("message") or (event.get("item") or {}).get("text") or "Codex 事件报错"
                        outcome.error = str(detail)[:2000]

        def consume_stderr() -> None:
            assert process.stderr is not None
            with stderr_path.open("w", encoding="utf-8", errors="replace", newline="\n") as raw:
                for line in process.stderr:
                    raw.write(line)
                    raw.flush()

        threads = [
            threading.Thread(target=feed_stdin, name="codex-stdin", daemon=True),
            threading.Thread(target=consume_stdout, name="codex-stdout", daemon=True),
            threading.Thread(target=consume_stderr, name="codex-stderr", daemon=True),
        ]
        for thread in threads:
            thread.start()

        cancelled = False
        timed_out = False
        deadline = time.monotonic() + request.timeout_seconds
        while process.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                terminate_process_tree(process)
                break
            if time.monotonic() >= deadline:
                timed_out = True
                terminate_process_tree(process)
                break
            try:
                process.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            terminate_process_tree(process)
            if launch_guard:
                process.wait()  # 远程名额等进程退出后交还。
        for thread in threads:
            thread.join(timeout=5)
        for pipe in (process.stdin, process.stdout, process.stderr):
            try:
                if pipe is not None:
                    pipe.close()
            except OSError:
                pass
        outcome.elapsed_seconds = round(time.monotonic() - started, 3)
        outcome.returncode = process.returncode
        if outcome.session_id is None and request.resume_session_id:
            outcome.session_id = request.resume_session_id
        try:
            outcome.last_message = last_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            outcome.last_message = None
        if cancelled:
            outcome.state = "cancelled"
            outcome.error = "用户/上层已取消；已终止进程树，不判断写入是否完整"
        elif timed_out:
            outcome.state = "timed_out"
            outcome.error = f"Codex 执行超时（{request.timeout_seconds} 秒），已终止进程树"
        elif process.returncode != 0:
            outcome.state = "failed"
            outcome.error = outcome.error or f"Codex 退出码 {process.returncode}"
            tail = _tail(stderr_path)
            if tail and tail not in outcome.error:
                outcome.error = f"{outcome.error}: {tail}"
        elif not last_path.is_file() or not outcome.last_message:
            outcome.state = "protocol_error"
            outcome.error = "Codex 退出码 0 但没有最后消息；不能当作完成"
        else:
            outcome.state = "succeeded"
        outcome._event_callback = on_event
        return outcome
