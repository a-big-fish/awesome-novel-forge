# -*- coding: utf-8 -*-
"""市场风向 Agent 执行器。

MarketRunner 调用 codex exec;MockMarketRunner 用于测试与离线演示。
两者接口一致:run(job) -> dict(exit_code, report_path, session_id, tokens)
"""
import json
import pathlib
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROMPT_FILE = ROOT / "prompt" / "_template" / "market_researcher.md"
REPORT_DIR = pathlib.Path(__file__).resolve().parents[2] / "风向报告"
SOURCES = [
    "https://www.fanqiehub.com/",
    "https://www.fanqiehub.com/wordcloud",
    "https://wen1701.github.io/FanqieRankTracker/trend.html",
]

class BaseMarketRunner:
    def run(self, job, on_event=None):
        raise NotImplementedError

def codex_activity(value):
    """把 codex exec --json 的一条 JSONL 事件压成 UI 可读文本。"""
    if not isinstance(value, dict):
        return ""
    event_type = value.get("type", "")
    item = value.get("item") or {}
    if event_type == "thread.started":
        return f"会话已建立:{value.get('thread_id', '')}"
    if event_type == "turn.started":
        return "Codex 回合开始"
    if event_type in ("item.started", "item.updated"):
        kind = item.get("type", "item")
        action = "正在执行" if event_type == "item.started" else "更新"
        if kind == "command_execution" and item.get("command"):
            return f"{action}命令:{(item.get('command') or '').replace(chr(10), ' ')[:220]}"
        if kind == "web_search" and item.get("query"):
            return f"{action}搜索:{item.get('query')}"
        if kind == "reasoning":
            text = (item.get("text") or item.get("summary") or "").replace("\n", " ")
            return f"{action}推理:{text[:220]}"
        return f"{action}:{kind}"
    if event_type == "item.completed":
        kind = item.get("type", "item")
        if kind == "command_execution":
            text = (item.get("command") or "").replace("\n", " ")
            return f"命令完成:{text[:220]}"
        if kind == "web_search" and item.get("query"):
            return f"搜索完成:{item.get('query')}"
        if kind == "reasoning":
            text = (item.get("text") or item.get("summary") or "").replace("\n", " ")
            return f"推理:{text[:220]}"
        if kind == "agent_message":
            text = (item.get("text") or "").replace("\n", " ")
            return f"输出:{text[:220]}"
        return f"完成:{kind}"
    if event_type == "turn.completed":
        usage = value.get("usage") or {}
        tokens = usage.get("total_tokens")
        if tokens is None:
            tokens = (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0)
        return f"回合完成,tokens:{tokens}"
    if event_type in ("error", "turn.failed", "stream.error"):
        detail = value.get("message") or item.get("text") or "未知错误"
        return f"Codex 错误:{detail}"
    return ""


def validate_report(path):
    """验证 Codex 产出的报告具备最小可用结构。"""
    text = pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
    lowered = text.lower()
    checks = [
        "title:" in lowered,
        "核心结论" in text,
        "上升最快作品解析" in text,
        "选题建议" in text,
        len(text) >= 500,
    ]
    if not all(checks):
        raise ValueError("报告结构校验失败：需要 YAML 标题、核心结论、上升最快作品解析、选题建议且不少于 500 字符")

def build_task_prompt(prompt_path, date_text, report_path, work_dir=None):
    system_prompt = pathlib.Path(prompt_path).read_text(encoding="utf-8")
    work_dir = pathlib.Path(work_dir or (pathlib.Path(report_path).parent / "work" / date_text))
    return "\n\n".join([
        system_prompt,
        f"目标日期：{date_text}",
        "必须访问的热点源：",
        *[f"- {url}" for url in SOURCES],
        "本次调研工作区（只允许把中间文件写入这里的 raw/、scripts/、digests/ 子目录）：",
        str(work_dir),
        "请将最终报告写入下面这个绝对路径，不要输出报告全文到终端：",
        str(report_path),
        "报告应包含 YAML front matter（至少 title、date、sources）、核心结论、热门题材、上升最快作品解析、读者情绪、选题建议、风险提示。",
    ])

class MarketRunner(BaseMarketRunner):
    """真实执行器：流式读取 Codex CLI 的 JSONL 状态事件。"""

    def __init__(self, codex_bin="codex", prompt_path=None, report_dir=None, timeout=1800):
        self.codex_bin = codex_bin
        self.prompt_path = pathlib.Path(prompt_path or PROMPT_FILE)
        self.report_dir = pathlib.Path(report_dir or REPORT_DIR)
        self.timeout = timeout

    def run(self, job, on_event=None):
        date_text = job.get("date") or datetime.now().strftime("%Y-%m")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        log_dir = self.report_dir / ".logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = pathlib.Path(job.get("log_path") or log_dir / f"market-job-{job.get('id', 'latest')}.jsonl")
        report_path = self.report_dir / f"番茄小说热点风向报告_{date_text}.md"
        work_dir = self.report_dir / "work" / date_text
        for name in ("raw", "scripts", "digests"):
            (work_dir / name).mkdir(parents=True, exist_ok=True)
        last_message = work_dir / ".market-last-message.txt"
        prompt = build_task_prompt(self.prompt_path, date_text, report_path, work_dir)
        if report_path.exists():
            report_path.unlink()

        if on_event:
            on_event("启动 codex exec")
        cmd = [
            self.codex_bin, "exec", "--json",
            "--sandbox", "workspace-write",
            "-c", "sandbox_workspace_write.network_access=true",
            "--skip-git-repo-check",
            "-C", str(work_dir),
            # 最终报告要写入 report_dir 根目录；这里显式授权，避免沙盒把报告降级到 work_dir。
            "--add-dir", str(self.report_dir),
            "--output-last-message", str(last_message),
            "-",
        ]
        if on_event:
            on_event("启动命令:" + " ".join(cmd)[:500])

        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", cwd=str(work_dir),
        )
        if on_event:
            on_event(f"codex exec 进程已启动 (PID {proc.pid})，写入提示词")

        def write_stdin():
            try:
                proc.stdin.write(prompt)
                proc.stdin.flush()
            except Exception as exc:
                if on_event:
                    on_event(f"写入提示词失败:{exc}", source="stderr")
            finally:
                if proc.stdin:
                    proc.stdin.close()

        threading.Thread(target=write_stdin, daemon=True).start()

        stderr_lines = []

        def notify_stderr(line):
            text = line.strip()
            if not text:
                return
            stderr_lines.append(line)
            if on_event:
                # stderr 可能包含鉴权、网络或配置警告；全部进入事件流，避免零输出黑匣。
                on_event(f"CLI:{text[:240]}", source="stderr")

        stderr_thread = threading.Thread(target=lambda: [notify_stderr(line) for line in (proc.stderr or [])], daemon=True)
        stderr_thread.start()

        log_path.parent.mkdir(parents=True, exist_ok=True)
        stdout_lines = []
        started_at = time.monotonic()

        def read_stdout():
            with log_path.open("w", encoding="utf-8") as log_file:
                for line in proc.stdout or []:
                    stdout_lines.append(line)
                    log_file.write(line)
                    log_file.flush()
                    if not on_event:
                        continue
                    try:
                        activity = codex_activity(json.loads(line))
                        if activity:
                            on_event(activity)
                    except Exception:
                        continue

        stdout_thread = threading.Thread(target=read_stdout, daemon=True)
        stdout_thread.start()

        while proc.poll() is None:
            if time.monotonic() - started_at > self.timeout:
                proc.kill()
                proc.wait()
                detail = "".join(stderr_lines).strip()
                suffix = f"，最后 CLI 输出:{detail[-500:]}" if detail else "，stdout/stderr 均无输出"
                raise RuntimeError(f"codex exec 超时({self.timeout} 秒)，已终止进程{suffix}")
            time.sleep(0.2)
        stdout_thread.join(timeout=2)
        stderr_thread.join(timeout=2)

        if proc.returncode != 0:
            detail = "".join(stderr_lines).strip() or "codex exec 失败"
            raise RuntimeError(f"codex exec 退出码 {proc.returncode}: {detail[-2000:]}")
        if not report_path.exists():
            # 兼容旧版 Codex 沙盒：如果模型把最终报告相对写入 work_dir，则迁移回根目录。
            candidates = sorted(work_dir.rglob(report_path.name), key=lambda p: p.stat().st_mtime, reverse=True)
            if candidates:
                candidate = candidates[0]
                report_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(candidate), str(report_path))
                if on_event:
                    on_event(f"已恢复最终报告:{candidate} -> {report_path}")
        if not report_path.exists():
            raise RuntimeError("Codex 未写出目标报告文件")
        validate_report(report_path)

        tokens = 0

        def walk_usage(value):
            nonlocal tokens
            if isinstance(value, dict):
                usage = value.get("total_token_usage") or value.get("usage") or {}
                if isinstance(usage, dict) and usage.get("total_tokens") is not None:
                    tokens = max(tokens, int(usage["total_tokens"] or 0))
                for child in value.values():
                    walk_usage(child)
            elif isinstance(value, list):
                for child in value:
                    walk_usage(child)

        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                walk_usage(json.loads(line))
            except Exception:
                continue
        last_message.unlink(missing_ok=True)
        return {
            "exit_code": proc.returncode,
            "report_path": str(report_path),
            "session_id": f"market-{date_text}-{int(datetime.now().timestamp())}",
            "tokens": tokens,
            "log_path": str(log_path),
        }

class MockMarketRunner(BaseMarketRunner):
    """测试执行器：直接生成结构合规的示例报告。"""

    def __init__(self, report_dir=None):
        self.report_dir = pathlib.Path(report_dir or REPORT_DIR)

    def run(self, job, on_event=None):
        date_text = job.get("date") or datetime.now().strftime("%Y-%m")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        path = self.report_dir / f"番茄小说热点风向报告_{date_text}.md"
        if on_event:
            on_event("生成 mock 市场报告")
        path.write_text("""---
title: 番茄小说热点风向示例报告
date: 2026-08
sources:
  - https://www.fanqiehub.com/
  - https://www.fanqiehub.com/wordcloud
---

# 番茄小说热点风向示例报告

## 核心结论
近期热点集中在都市轻奇、职场逆袭、年代生活三条主线，读者更偏好快节奏与强情绪反馈。

## 热门题材
- 都市轻奇
- 职场逆袭
- 年代生活

## 上升最快作品解析
《示例黑马书名》：书名采用“身份反差 + 核心能力 + 即时冲突”结构；题材偏都市轻奇，主角是被低估的普通从业者，核心钩子是第一章公开打脸与能力曝光。可迁移点是让书名直接承诺爽点，并在前三章完成一次完整验证。

## 读者情绪
读者期待可验证的成长目标，讨厌无意义冲突与拖更感。近期的评论区情绪显示，读者对“身份反差、专业能力、日常烟火气”更敏感；如果前三章没有给出可期待的利益冲突或关系压力，弃书风险会明显上升。

## 选题建议
优先设计三章内可见的爽点闭环，标题与简介保留明确身份反差。建议用“人物目标—外部阻力—即时反馈”组织开篇，同时保留一条长期悬念；题材标签不要堆砌，只保留最能代表冲突来源和情绪爽点的三到五个标签。

## 风险提示
同题材供给增多，需避免模板化开头。若只模仿词云而缺少人物动机，报告可能被算法误判为重复内容；选题前应检查同类爆款的差异化卖点，并在写作时持续验证读者留存信号。示例报告仅用于测试闭环，不应替代正式调研。
""", encoding="utf-8")
        log_path = pathlib.Path(job.get("log_path") or path.with_suffix(".mock.jsonl"))
        log_path.touch()
        return {"exit_code": 0, "report_path": str(path), "session_id": "mock-market", "tokens": 1000, "log_path": str(log_path)}
