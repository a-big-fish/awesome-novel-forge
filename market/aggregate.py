# -*- coding: utf-8 -*-
"""调用 oh-story 的 aggregate-rank.js，把榜单事实聚合成报告可用的输入。

本项目不重写聚合逻辑：聚合交给上游脚本，Python 只负责传参与收产物。
"""

from __future__ import annotations

import os
import pathlib
import subprocess

from market import skill_source

AGGREGATE_SCRIPT = ("scripts", "aggregate-rank.js")


def aggregate_script(profile) -> pathlib.Path:
    """取当前 profile 对应 skill 的聚合脚本（热更换，调用时解析）。"""

    return skill_source.skill_file(profile.skill_name, *AGGREGATE_SCRIPT)


def aggregate_args(profile) -> list[str]:
    if profile.scope == "short":
        return ["--sparse", "10", "--scale", "short"]
    return []


def run_rank_aggregate(profile, fact_files, out_path, *, timeout: int = 180,
                       on_event=None) -> pathlib.Path | None:
    """跑聚合脚本；失败返回 None 并报事件，不阻断 L1 报告。"""

    fact_files = [str(path) for path in fact_files or [] if pathlib.Path(path).is_file()]
    if not fact_files:
        return None
    out_path = pathlib.Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    script = aggregate_script(profile)
    command = [os.environ.get("NODE_BIN", "node"), str(script), *fact_files,
               "--out", str(out_path), *aggregate_args(profile)]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
    except Exception as exc:
        if on_event:
            on_event(f"聚合调用失败（已跳过）：{exc}", source="collector")
        return None
    if completed.returncode != 0 or not out_path.is_file():
        detail = (completed.stderr or completed.stdout or "").strip()[-300:]
        if on_event:
            on_event(f"聚合脚本退出码 {completed.returncode}（已跳过）：{detail}", source="collector")
        return None
    if on_event:
        on_event(f"榜单聚合完成：{out_path.name}")
    return out_path
