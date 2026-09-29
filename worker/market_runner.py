# -*- coding: utf-8 -*-
"""市场风向 Agent 执行器。

MarketRunner 调用 codex exec;MockMarketRunner 用于测试与离线演示。
两者接口一致:run(job) -> dict(exit_code, report_path, session_id, tokens)
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime

from market.collectors.fanqie import collect_fanqie_facts
from market.cancellation import JobCancelled, check_cancelled, terminate_process_tree
from market.model_config import require_model_config
from market.profiles import FANQIE_LONG, get_profile

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROMPT_FILE = ROOT / "prompt" / "_template" / "platform_researcher.md"
REPORT_DIR = pathlib.Path(__file__).resolve().parents[2] / "风向报告"
SOURCES = list(FANQIE_LONG.sources)
TASK_CONTENT = FANQIE_LONG.task_content
MODEL_API_KEY_ENV = "NOVEL_CREATOR_MODEL_API_KEY"


def configured_models(model_config):
    """返回按优先级排列的请求模型；兼容旧版单 MODELNAME 配置。"""

    models = []
    for item in model_config.get("MODELS") or []:
        name = str(item.get("name", "") if isinstance(item, dict) else item).strip()
        if name and name not in models:
            models.append(name)
    legacy = str(model_config.get("MODELNAME", "")).strip()
    if legacy and legacy not in models:
        models.insert(0, legacy)
    return models


def model_provider_args(model_config, model_name=None):
    """生成单次 Codex CLI 的 Provider 参数；API Key 永不进入命令行。"""

    model_name = model_name or model_config["MODELNAME"]
    return [
        "--ignore-user-config",
        "--model", model_name,
        "-c", 'model_provider="novel_creator"',
        "-c", 'model_providers.novel_creator.name="Novel Creator Gateway"',
        "-c", f'model_providers.novel_creator.base_url={json.dumps(model_config["BASEURL"])}',
        "-c", f'model_providers.novel_creator.env_key="{MODEL_API_KEY_ENV}"',
        "-c", 'model_providers.novel_creator.wire_api="responses"',
        "-c", "model_providers.novel_creator.requires_openai_auth=false",
    ]


def model_process_env(model_config, base_env=None):
    child_env = dict(base_env if base_env is not None else os.environ)
    child_env[MODEL_API_KEY_ENV] = model_config["APIKEY"]
    return child_env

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


def validate_report(path, profile_key=None):
    """验证 Codex 产出的报告具备最小可用结构。"""
    profile = get_profile(profile_key)
    text = pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
    lowered = text.lower()
    checks = [
        "title:" in lowered,
        all(section in text for section in profile.required_sections),
        len(text) >= 500,
    ]
    if not all(checks):
        required = "、".join(profile.required_sections)
        raise ValueError(f"报告结构校验失败：{profile.display_name}需要 YAML 标题、{required}且不少于 500 字符")


def publish_report(staged_path, report_path, profile_key=None):
    """校验成功后原子替换正式报告，失败时保留旧报告。"""

    staged_path = pathlib.Path(staged_path)
    report_path = pathlib.Path(report_path)
    validate_report(staged_path, profile_key)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    staged_path.replace(report_path)
    return report_path


def user_log_path_for(report_path):
    """用户可读日志与正式报告同名绑定，但统一存放在 logs/。"""

    report_path = pathlib.Path(report_path)
    return report_path.parent / "logs" / f"{report_path.stem}.log.md"


def _display_time(value):
    text = value.astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    return f"{text[:-2]}:{text[-2:]}"


def write_user_log(*, report_path, period, started_at, finished_at, result, task_content=TASK_CONTENT):
    """覆盖写入一份与当前正式报告对应的精简生成记录。"""

    report_path = pathlib.Path(report_path)
    path = user_log_path_for(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    seconds = max(0, int((finished_at - started_at).total_seconds()))
    minutes, remain = divmod(seconds, 60)
    duration = f"{minutes}分{remain}秒" if minutes else f"{remain}秒"
    content = "\n".join([
        "# 生成记录",
        "",
        f"- 报告周期：{period}",
        f"- 任务开始：{_display_time(started_at)}",
        f"- 任务内容：{task_content}",
        f"- 任务完成：{_display_time(finished_at)}",
        f"- 执行结果：{result}",
        f"- 对应报告：{report_path.name}",
        f"- 执行耗时：{duration}",
        "",
    ])
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)
    return path

def build_task_prompt(prompt_path, date_text, report_path, work_dir=None, profile_key=None, collection_manifest=None):
    profile = get_profile(profile_key)
    system_prompt = pathlib.Path(prompt_path).read_text(encoding="utf-8")
    work_dir = pathlib.Path(work_dir or (pathlib.Path(report_path).parent / "work" / date_text))
    skill_prompt = profile.skill_path.read_text(encoding="utf-8")
    market_references = [path.read_text(encoding="utf-8") for path in profile.reference_paths]
    collection_manifest = collection_manifest or {
        "status": "not-run",
        "fact_files": [],
        "error": "仅构建提示词，尚未执行采集器",
    }
    facts = collection_manifest.get("fact_files") or []
    fact_block = "\n".join(f"- {path}" for path in facts) or "- 无；必须在报告中标记采集事实缺失"
    return "\n\n".join([
        system_prompt,
        "以下是项目内维护的市场 Skill、固定版本上游规范与本市场规范，必须共同遵守：",
        skill_prompt,
        *market_references,
        f"市场配置：{profile.key}（{profile.market} / {profile.scope}）",
        f"目标日期：{date_text}",
        "职责边界：平台雷达集成采集器已经产生客观榜单与作品字段；你只负责读取事实、判断模式并形成结论。不要重新执行上游文档中的 agent-browser/CDP 采集步骤，不得绕过采集结果自行编造榜单事实。",
        f"采集状态：{collection_manifest.get('status', 'unknown')}",
        f"采集错误：{collection_manifest.get('error') or '无'}",
        "本次采集事实文件（优先级高于历史知识与二手摘要）：",
        fact_block,
        "必须访问的热点源：",
        *[f"- {url}" for url in profile.sources],
        "本次调研工作区（只允许把中间文件写入这里的 raw/、scripts/、digests/ 子目录）：",
        str(work_dir),
        "请将最终报告写入下面这个绝对路径，不要输出报告全文到终端：",
        str(report_path),
        "报告应包含 YAML front matter（至少 title、date、profile、collection_status、sources）。必需章节："
        + "、".join(profile.required_sections) + "。",
        "番茄当前采集事实不提供官方完读率。短篇报告可分析完读风险及代理信号，但必须把推断与事实分开，不得伪造完读率数值。",
    ])

class MarketRunner(BaseMarketRunner):
    """真实执行器：流式读取 Codex CLI 的 JSONL 状态事件。"""

    def __init__(self, codex_bin="codex", prompt_path=None, report_dir=None, timeout=1800):
        self.codex_bin = codex_bin
        self.prompt_path = pathlib.Path(prompt_path or PROMPT_FILE)
        self.report_dir = pathlib.Path(report_dir or REPORT_DIR)
        self.timeout = timeout

    def run(self, job, on_event=None):
        profile = get_profile(job.get("profile"))
        date_text = job.get("date") or datetime.now().strftime("%Y-%m")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        log_dir = self.report_dir / ".logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = pathlib.Path(job.get("log_path") or log_dir / f"market-job-{job.get('id', 'latest')}.jsonl")
        stderr_path = pathlib.Path(job.get("stderr_path") or log_path.with_name("stderr.log"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.touch(exist_ok=True)
        stderr_path.touch(exist_ok=True)
        report_path = self.report_dir / f"{profile.report_prefix}_{date_text}.md"
        work_dir = self.report_dir / "work" / date_text / profile.key
        for name in ("raw", "scripts", "digests", "output"):
            (work_dir / name).mkdir(parents=True, exist_ok=True)
        staged_report = work_dir / "output" / report_path.name
        last_message = work_dir / ".market-last-message.txt"
        staged_report.unlink(missing_ok=True)

        model_config = require_model_config()
        def board_progress(board, progress):
            if on_event:
                on_event(f"{board}：{progress.get('current_category', '更新进度')}",
                         source="collector", board=board, progress=progress)

        cancel_event = job.get("cancel_event")
        check_cancelled(cancel_event)
        collection = collect_fanqie_facts(profile, work_dir, log_path.parent, on_event,
                                          on_progress=board_progress,
                                          collector_mode=job.get("collector_mode", "http"),
                                          rank_workers=job.get("rank_workers"), cancel_event=cancel_event)
        check_cancelled(cancel_event)
        if on_event:
            on_event("榜单采集完成，正在准备报告分析", phase="analyze")
        prompt = build_task_prompt(
            self.prompt_path, date_text, staged_report, work_dir, profile.key, collection
        )

        use_local_codex = bool(model_config.get("USE_LOCAL_CODEX", False))
        models = [None] if use_local_codex else configured_models(model_config)
        if not models:
            raise RuntimeError("模型配置中没有可用模型")

        if on_event and use_local_codex:
            on_event("使用本机 Codex CLI 默认配置")
        child_env = dict(os.environ) if use_local_codex else model_process_env(model_config)
        attempt_errors = []
        active_log_path = log_path
        active_stderr_path = stderr_path
        proc = None
        attempt = 0
        model_name = None

        for attempt, model_name in enumerate(models, start=1):
            check_cancelled(cancel_event)
            staged_report.unlink(missing_ok=True)
            last_message.unlink(missing_ok=True)
            active_log_path = log_path if attempt == 1 else log_path.with_name(
                f"{log_path.stem}.fallback-{attempt}{log_path.suffix}"
            )
            active_stderr_path = stderr_path if attempt == 1 else stderr_path.with_name(
                f"{stderr_path.stem}.fallback-{attempt}{stderr_path.suffix}"
            )
            active_log_path.parent.mkdir(parents=True, exist_ok=True)
            active_stderr_path.parent.mkdir(parents=True, exist_ok=True)

            provider_args = [] if use_local_codex else model_provider_args(model_config, model_name)
            permission_args = ["--approve-for-me"] if use_local_codex else [
                "--sandbox", "workspace-write",
                "-c", "sandbox_workspace_write.network_access=true",
                "-c", 'windows.sandbox="unelevated"',
            ]
            if on_event:
                if use_local_codex:
                    on_event("启动本机 codex exec")
                else:
                    prefix = "主模型" if attempt == 1 else f"备用模型 {attempt - 1}"
                    on_event(f"{prefix}：{model_name}，启动 codex exec")

            cmd = [
                self.codex_bin, "exec", "--json",
                *provider_args,
                *permission_args,
                "--skip-git-repo-check",
                "-C", str(work_dir),
                "--add-dir", str(self.report_dir),
                "--output-last-message", str(last_message),
                "-",
            ]
            if on_event:
                on_event("启动命令:" + " ".join(cmd)[:500])

            stderr_lines = []
            try:
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", cwd=str(work_dir), env=child_env,
                )
                if on_event:
                    on_event(f"codex exec 进程已启动 (PID {proc.pid})，写入提示词")

                def write_stdin(current_proc=proc):
                    try:
                        current_proc.stdin.write(prompt)
                        current_proc.stdin.flush()
                    except Exception as exc:
                        if on_event:
                            on_event(f"写入提示词失败:{exc}", source="stderr")
                    finally:
                        if current_proc.stdin:
                            current_proc.stdin.close()

                threading.Thread(target=write_stdin, daemon=True).start()

                def read_stderr(current_proc=proc, current_path=active_stderr_path):
                    with current_path.open("w", encoding="utf-8") as stderr_file:
                        for line in current_proc.stderr or []:
                            stderr_file.write(line)
                            stderr_file.flush()
                            text = line.strip()
                            if not text:
                                continue
                            stderr_lines.append(line)
                            if on_event:
                                on_event(f"CLI:{text[:240]}", source="stderr")

                stderr_thread = threading.Thread(target=read_stderr, daemon=True)
                stderr_thread.start()

                def read_stdout(current_proc=proc, current_path=active_log_path):
                    with current_path.open("w", encoding="utf-8") as log_file:
                        for line in current_proc.stdout or []:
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
                started_at = time.monotonic()

                while proc.poll() is None:
                    if cancel_event is not None and cancel_event.is_set():
                        terminate_process_tree(proc)
                        proc.wait(timeout=10)
                        raise JobCancelled("用户已终止任务")
                    if time.monotonic() - started_at > self.timeout:
                        terminate_process_tree(proc)
                        proc.wait()
                        detail = "".join(stderr_lines).strip()
                        suffix = f"，最后 CLI 输出:{detail[-500:]}" if detail else "，stdout/stderr 均无输出"
                        raise RuntimeError(f"codex exec 超时({self.timeout} 秒)，已终止进程{suffix}")
                    time.sleep(0.2)
                stdout_thread.join(timeout=2)
                stderr_thread.join(timeout=2)
                check_cancelled(cancel_event)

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
                        if on_event:
                            on_event(f"已恢复临时报告:{candidate} -> {staged_report}")
                if not staged_report.exists():
                    raise RuntimeError("Codex 未写出目标报告文件")

                check_cancelled(cancel_event)
                if on_event:
                    on_event("分析完成，正在校验并发布报告", phase="publish")
                publish_report(staged_report, report_path, profile.key)
                if on_event and not use_local_codex:
                    on_event(f"模型 {model_name} 执行成功")
                break
            except JobCancelled:
                raise
            except Exception as exc:
                check_cancelled(cancel_event)
                label = "本机 Codex CLI" if use_local_codex else str(model_name)
                attempt_errors.append(f"{label}: {exc}")
                if attempt >= len(models):
                    raise RuntimeError("所有可用模型均执行失败：" + " | ".join(attempt_errors)) from exc
                if on_event:
                    on_event(
                        f"模型 {model_name} 执行失败，切换下一个备用模型：{str(exc)[:300]}",
                        source="stderr",
                    )
        else:
            raise RuntimeError("所有可用模型均执行失败")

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

        for line in active_log_path.read_text(encoding="utf-8", errors="replace").splitlines():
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
            "log_path": str(active_log_path),
            "stderr_path": str(active_stderr_path),
            "model": "local-codex-default" if use_local_codex else model_name,
            "model_attempts": attempt,
            "collection": collection,
        }

class MockMarketRunner(BaseMarketRunner):
    """测试执行器：直接生成结构合规的示例报告。"""

    def __init__(self, report_dir=None):
        self.report_dir = pathlib.Path(report_dir or REPORT_DIR)

    def run(self, job, on_event=None):
        profile = get_profile(job.get("profile"))
        date_text = job.get("date") or datetime.now().strftime("%Y-%m")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        path = self.report_dir / f"{profile.report_prefix}_{date_text}.md"
        work_dir = self.report_dir / "work" / date_text / profile.key / "output"
        work_dir.mkdir(parents=True, exist_ok=True)
        staged_path = work_dir / path.name
        if on_event:
            on_event("生成 mock 市场报告")
        staged_path.write_text("""---
title: 番茄市场风向示例报告
date: 2026-08
profile: mock
collection_status: mock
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

## 情绪热度
短篇口径关注委屈、压抑、反击与释然等情绪链条；示例只验证结构，不代表真实市场事实。

## 题材热点
短篇示例以家庭矛盾和关系反转作为测试标签，正式报告必须回到采集事实核验。

## 开篇与反转
开篇三行需要建立异常、损失或关系压力，反转必须重写人物关系，而不是只补充信息。

## 下次复扫
在七天内复扫榜单，核对同一题材是否持续出现；没有官方完读率时只记录代理信号和数据缺口。
""", encoding="utf-8")
        publish_report(staged_path, path, profile.key)
        log_path = pathlib.Path(job.get("log_path") or path.with_suffix(".mock.jsonl"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.touch()
        stderr_path = pathlib.Path(job.get("stderr_path") or log_path.with_name("stderr.log"))
        stderr_path.parent.mkdir(parents=True, exist_ok=True)
        stderr_path.touch()
        return {
            "exit_code": 0,
            "report_path": str(path),
            "session_id": "mock-market",
            "tokens": 1000,
            "log_path": str(log_path),
            "stderr_path": str(stderr_path),
        }
