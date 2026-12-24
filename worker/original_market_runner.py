# -*- coding: utf-8 -*-
"""用户原始“市场风向”报告执行器。

这一模块只使用项目原有的 market_researcher.md，不加载平台扫榜插件，
也不执行番茄长/短篇固定采集器。它保留最早的“让 Codex 访问热点源并
综合判断”的报告生成方式。
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import threading
import time
from datetime import datetime

from market.collectors.hot_sources import collect_hot_sources, write_digest
from market.model_config import require_model_config
from worker.market_runner import (
    MODEL_API_KEY_ENV,
    analysis_sandbox_args,
    codex_activity,
    configured_models,
    model_process_env,
    model_provider_args,
    total_tokens_from_log,
)


ROOT = pathlib.Path(__file__).resolve().parents[1]
PROMPT_FILE = ROOT / "prompt" / "_template" / "market_researcher.md"
REPORT_DIR = pathlib.Path(__file__).resolve().parents[2] / "风向报告"
REPORT_PREFIX = "番茄小说热点风向报告"
TASK_CONTENT = "使用项目原有市场风向 Skill，访问热点词云、趋势与话题来源，生成综合市场风向报告"
SOURCES = (
    "https://www.fanqiehub.com/",
    "https://www.fanqiehub.com/wordcloud",
    "https://wen1701.github.io/FanqieRankTracker/trend.html",
)


def validate_original_report(path):
    text = pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
    lowered = text.lower()
    checks = [
        "title:" in lowered,
        "核心结论" in text,
        "热门题材" in text,
        "上升最快作品解析" in text,
        "读者情绪" in text,
        "选题建议" in text,
        "风险提示" in text,
        len(text) >= 500,
    ]
    if not all(checks):
        raise ValueError(
            "市场风向报告结构校验失败：需要 YAML 标题、核心结论、热门题材、"
            "上升最快作品解析、读者情绪、选题建议、风险提示且不少于 500 字符"
        )


def build_original_prompt(prompt_path, date_text, report_path, work_dir=None,
                          manifest=None, digest_path=None):
    """装配市场风向任务提示词。

    采集已由服务侧完成，因此这里只给事实文件与摘要，**不再要求模型访问网址**。
    """

    system_prompt = pathlib.Path(prompt_path).read_text(encoding="utf-8")
    work_dir = pathlib.Path(work_dir or (pathlib.Path(report_path).parent / "work" / date_text / "market"))
    manifest = manifest or {}
    facts = [str(path) for path in manifest.get("fact_files") or []]
    gaps = manifest.get("gaps") or []
    fact_block = "\n".join(f"- {path}" for path in facts) or "- 无：所有来源均失败，只能写数据缺口"
    gap_block = "\n".join(
        f"- {gap.get('source_id')}：{gap.get('status')}"
        + (f"（{gap.get('error')}）" if gap.get("error") else "")
        for gap in gaps
    ) or "- 无"
    return "\n\n".join(
        [
            system_prompt,
            f"目标日期：{date_text}",
            "这是“市场风向”模块：只执行项目原有的市场调研方法，不加载平台雷达中的番茄长篇/短篇借鉴策略。",
            "本期外部来源已由服务侧采集器抓取完成，**不要访问任何网址**；只读下面列出的事实文件。",
            f"采集状态：{manifest.get('status', 'unknown')}"
            f"（成功 {manifest.get('ok_count', 0)}/{manifest.get('total_count', 0)}）",
            "本次采集的事实文件（原始响应，只读）：",
            fact_block,
            f"结构化摘要（优先读这一份）：{digest_path or '（无）'}",
            "本期数据缺口（必须在报告中标明，且不得据此编造结论）：",
            gap_block,
            "本次调研工作区（中间文件只写 scripts/、digests/，不要改动 raw/）：",
            str(work_dir),
            "请把最终报告写入这个绝对路径，不要在终端重复输出全文：",
            str(report_path),
            "报告必须包含 YAML front matter（至少 title、date、sources），以及核心结论、热门题材、上升最快作品解析、读者情绪、选题建议、风险提示。",
        ]
    )


class OriginalMarketRunner:
    def __init__(self, codex_bin="codex", prompt_path=None, report_dir=None, timeout=1800):
        self.codex_bin = codex_bin
        self.prompt_path = pathlib.Path(prompt_path or PROMPT_FILE)
        self.report_dir = pathlib.Path(report_dir or REPORT_DIR)
        self.timeout = timeout

    def run(self, job, on_event=None):
        date_text = job.get("date") or datetime.now().strftime("%Y-%m")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        work_dir = self.report_dir / "work" / date_text / "market"
        for name in ("raw", "scripts", "digests", "output"):
            (work_dir / name).mkdir(parents=True, exist_ok=True)

        report_path = self.report_dir / f"{REPORT_PREFIX}_{date_text}.md"
        staged_report = work_dir / "output" / report_path.name
        last_message = work_dir / ".market-last-message.txt"
        base_log_path = pathlib.Path(
            job.get("log_path") or self.report_dir / ".logs" / f"market-job-{job.get('id', 'latest')}.jsonl"
        )
        base_stderr_path = pathlib.Path(job.get("stderr_path") or base_log_path.with_name("stderr.log"))
        base_log_path.parent.mkdir(parents=True, exist_ok=True)
        base_stderr_path.parent.mkdir(parents=True, exist_ok=True)
        staged_report.unlink(missing_ok=True)

        prompt = None  # 采集成功后再装配
        model_config = require_model_config()
        use_local_codex = bool(model_config.get("USE_LOCAL_CODEX", False))
        models = [None] if use_local_codex else configured_models(model_config)
        if not models:
            raise RuntimeError("模型配置中没有可用模型")

        child_env = dict(os.environ) if use_local_codex else model_process_env(model_config)
        active_log_path = base_log_path
        active_stderr_path = base_stderr_path
        attempt_errors = []
        model_name = None
        attempt = 0
        proc = None

        if on_event and use_local_codex:
            on_event("市场风向：使用本机 Codex CLI 默认配置")

        if on_event:
            on_event("市场风向：服务侧采集外部热点来源")
        collected = collect_hot_sources(
            work_dir,
            on_event=on_event,
            cancel_event=job.get("cancel_event"),
        )
        manifest = collected["manifest"]
        digest_path = write_digest(work_dir, collected["payloads"], manifest)
        if on_event:
            on_event(f"市场风向：采集完成 {manifest['ok_count']}/{manifest['total_count']}，"
                     f"摘要={digest_path}")
        prompt = build_original_prompt(
            self.prompt_path, date_text, staged_report, work_dir,
            manifest=manifest, digest_path=digest_path,
        )

        for attempt, model_name in enumerate(models, start=1):
            staged_report.unlink(missing_ok=True)
            last_message.unlink(missing_ok=True)
            active_log_path = (
                base_log_path
                if attempt == 1
                else base_log_path.with_name(f"{base_log_path.stem}.fallback-{attempt}{base_log_path.suffix}")
            )
            active_stderr_path = (
                base_stderr_path
                if attempt == 1
                else base_stderr_path.with_name(
                    f"{base_stderr_path.stem}.fallback-{attempt}{base_stderr_path.suffix}"
                )
            )
            provider_args = [] if use_local_codex else model_provider_args(model_config, model_name)
            permission_args = analysis_sandbox_args()
            if on_event:
                label = "本机默认模型" if use_local_codex else (
                    f"主模型 {model_name}" if attempt == 1 else f"备用模型 {attempt - 1} {model_name}"
                )
                on_event(f"市场风向：启动 {label}")

            cmd = [
                self.codex_bin,
                "exec",
                "--json",
                *provider_args,
                *permission_args,
                "--skip-git-repo-check",
                "-C",
                str(work_dir),
                "--add-dir",
                str(self.report_dir),
                "--output-last-message",
                str(last_message),
                "-",
            ]
            stderr_lines = []
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    cwd=str(work_dir),
                    env=child_env,
                )

                def write_stdin(current_proc=proc):
                    try:
                        current_proc.stdin.write(prompt)
                        current_proc.stdin.flush()
                    finally:
                        if current_proc.stdin:
                            current_proc.stdin.close()

                threading.Thread(target=write_stdin, daemon=True).start()

                def read_stderr(current_proc=proc, current_path=active_stderr_path):
                    with current_path.open("w", encoding="utf-8") as target:
                        for line in current_proc.stderr or []:
                            target.write(line)
                            target.flush()
                            if line.strip():
                                stderr_lines.append(line)
                                if on_event:
                                    on_event(f"CLI:{line.strip()[:240]}", source="stderr")

                def read_stdout(current_proc=proc, current_path=active_log_path):
                    with current_path.open("w", encoding="utf-8") as target:
                        for line in current_proc.stdout or []:
                            target.write(line)
                            target.flush()
                            if on_event:
                                try:
                                    activity = codex_activity(json.loads(line))
                                    if activity:
                                        on_event(activity)
                                except Exception:
                                    pass

                stderr_thread = threading.Thread(target=read_stderr, daemon=True)
                stdout_thread = threading.Thread(target=read_stdout, daemon=True)
                stderr_thread.start()
                stdout_thread.start()
                started = time.monotonic()
                while proc.poll() is None:
                    if time.monotonic() - started > self.timeout:
                        proc.kill()
                        proc.wait()
                        raise RuntimeError(f"codex exec 超时({self.timeout} 秒)")
                    time.sleep(0.2)
                stdout_thread.join(timeout=2)
                stderr_thread.join(timeout=2)

                if proc.returncode != 0:
                    detail = "".join(stderr_lines).strip() or "codex exec 失败"
                    raise RuntimeError(f"codex exec 退出码 {proc.returncode}: {detail[-2000:]}")

                if not staged_report.exists():
                    candidates = sorted(
                        work_dir.rglob(report_path.name),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )
                    if candidates:
                        candidate = candidates[0]
                        staged_report.parent.mkdir(parents=True, exist_ok=True)
                        if candidate != staged_report:
                            shutil.move(str(candidate), str(staged_report))
                if not staged_report.exists():
                    raise RuntimeError("Codex 未写出目标报告文件")

                validate_original_report(staged_report)
                report_path.parent.mkdir(parents=True, exist_ok=True)
                staged_report.replace(report_path)
                break
            except Exception as exc:
                label = "本机 Codex CLI" if use_local_codex else str(model_name)
                attempt_errors.append(f"{label}: {exc}")
                if attempt >= len(models):
                    raise RuntimeError("所有可用模型均执行失败：" + " | ".join(attempt_errors)) from exc
                if on_event:
                    on_event(
                        f"模型 {model_name} 执行失败，切换下一个备用模型：{str(exc)[:300]}",
                        source="stderr",
                    )

        tokens = total_tokens_from_log(active_log_path) if active_log_path.exists() else 0

        last_message.unlink(missing_ok=True)
        return {
            "exit_code": proc.returncode if proc else 0,
            "report_path": str(report_path),
            "session_id": f"market-{date_text}-{int(datetime.now().timestamp())}",
            "tokens": tokens,
            "log_path": str(active_log_path),
            "stderr_path": str(active_stderr_path),
            "model": "local-codex-default" if use_local_codex else model_name,
            "model_attempts": attempt,
            "manifest_path": manifest.get("manifest_path", ""),
            "digest_path": str(digest_path),
            "collection": {
                "status": manifest.get("status"),
                "ok_count": manifest.get("ok_count"),
                "total_count": manifest.get("total_count"),
                "gaps": manifest.get("gaps") or [],
            },
        }


class MockOriginalMarketRunner:
    def __init__(self, report_dir=None):
        self.report_dir = pathlib.Path(report_dir or REPORT_DIR)

    def run(self, job, on_event=None):
        date_text = job.get("date") or datetime.now().strftime("%Y-%m")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        path = self.report_dir / f"{REPORT_PREFIX}_{date_text}.md"
        if on_event:
            on_event("生成 mock 原始市场风向报告")
        path.write_text(
            """---
title: 番茄小说热点风向示例报告
date: 2026-09
sources:
  - https://www.fanqiehub.com/
---

# 番茄小说热点风向示例报告

## 核心结论
这是用于验证原始市场风向模块独立运行的示例内容。报告聚焦热点来源的综合判断，不加载平台雷达策略。

## 热门题材
都市、年代、悬疑等方向需要结合当期热点来源确认，示例内容不代表真实市场结论。

## 上升最快作品解析
示例作品仅用于结构校验。正式任务必须访问来源并核验作品名、排名与趋势，不得凭历史印象补全。

## 读者情绪
关注读者对开局速度、关系压力、身份反差和即时反馈的变化，并区分可观察信号与分析判断。

## 选题建议
把热点信号转为可执行的主角身份、核心矛盾、开局钩子与标签组合，同时避免直接复制榜单作品。

## 风险提示
来源加载失败、榜单时效性与样本偏差都可能影响判断。正式报告必须写清数据缺口与时间范围。

## 执行说明
原始市场风向模块的价值在于把多个热点来源放在一起综合判断，而不是把单一榜单直接当成结论。正式运行时需要交叉检查词云、趋势页面、近期作品变化以及来源更新时间；如果某个来源无法访问，应明确标注缺口，并降低对应结论的确定性。开书建议也不能只复制热门标签，而应进一步落到主角身份、核心欲望、冲突对象、前三章节奏和长期悬念上，再与同类作品做差异化比较。该段示例文字只用于自动化测试，确保原始 Skill 的报告结构、发布流程和日志链路保持独立完整。
""",
            encoding="utf-8",
        )
        validate_original_report(path)
        log_path = pathlib.Path(job.get("log_path") or path.with_suffix(".mock.jsonl"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.touch()
        stderr_path = pathlib.Path(job.get("stderr_path") or log_path.with_name("stderr.log"))
        stderr_path.touch()
        return {
            "exit_code": 0,
            "report_path": str(path),
            "session_id": "mock-original-market",
            "tokens": 1000,
            "log_path": str(log_path),
            "stderr_path": str(stderr_path),
        }
