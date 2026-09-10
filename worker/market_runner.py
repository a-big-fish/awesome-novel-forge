# -*- coding: utf-8 -*-
"""市场风向 Agent 执行器。

MarketRunner 调用 codex exec;MockMarketRunner 用于测试与离线演示。
两者接口一致:run(job) -> dict(exit_code, report_path, session_id, tokens)
"""
import json
import pathlib
import re
import subprocess
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROMPT_FILE = pathlib.Path(__file__).resolve().parents[2] / "docs" / "agents" / "market_researcher.md"
REPORT_DIR = pathlib.Path(__file__).resolve().parents[2] / "风向报告"
SOURCES = [
    "https://www.fanqiehub.com/",
    "https://www.fanqiehub.com/wordcloud",
    "https://wen1701.github.io/FanqieRankTracker/trend.html",
]

class BaseMarketRunner:
    def run(self, job):
        raise NotImplementedError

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

def build_task_prompt(prompt_path, date_text, report_path):
    system_prompt = pathlib.Path(prompt_path).read_text(encoding="utf-8")
    return "\n\n".join([
        system_prompt,
        f"目标日期：{date_text}",
        "必须访问的热点源：",
        *[f"- {url}" for url in SOURCES],
        "请将最终报告写入下面这个绝对路径，不要输出报告全文到终端：",
        str(report_path),
        "报告应包含 YAML front matter（至少 title、date、sources）、核心结论、热门题材、上升最快作品解析、读者情绪、选题建议、风险提示。",
    ])

class MarketRunner(BaseMarketRunner):
    """真实执行器：让 Codex 读取热点网页并写出一篇报告。"""

    def __init__(self, codex_bin="codex", prompt_path=None, report_dir=None, timeout=1800):
        self.codex_bin = codex_bin
        self.prompt_path = pathlib.Path(prompt_path or PROMPT_FILE)
        self.report_dir = pathlib.Path(report_dir or REPORT_DIR)
        self.timeout = timeout

    def run(self, job):
        date_text = job.get("date") or datetime.now().strftime("%Y-%m")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        report_path = self.report_dir / f"番茄小说热点风向报告_{date_text}.md"
        last_message = self.report_dir / ".market-last-message.txt"
        prompt = build_task_prompt(self.prompt_path, date_text, report_path)
        if report_path.exists():
            report_path.unlink()
        cmd = [
            self.codex_bin, "exec", "--json",
            "--sandbox", "workspace-write",
            "-c", "sandbox_workspace_write.network_access=true",
            "--skip-git-repo-check",
            "-C", str(self.report_dir),
            "--output-last-message", str(last_message),
            "-",
        ]
        proc = subprocess.run(
            cmd, input=prompt, text=True, encoding="utf-8",
            capture_output=True, timeout=self.timeout,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "codex exec 失败").strip()[-2000:]
            raise RuntimeError(f"codex exec 退出码 {proc.returncode}: {detail}")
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
        for line in (proc.stdout or "").splitlines():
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
        }

class MockMarketRunner(BaseMarketRunner):
    """测试执行器：直接生成结构合规的示例报告。"""

    def __init__(self, report_dir=None):
        self.report_dir = pathlib.Path(report_dir or REPORT_DIR)

    def run(self, job):
        date_text = job.get("date") or datetime.now().strftime("%Y-%m")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        path = self.report_dir / f"番茄小说热点风向报告_{date_text}.md"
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
        return {"exit_code": 0, "report_path": str(path), "session_id": "mock-market", "tokens": 1000}
