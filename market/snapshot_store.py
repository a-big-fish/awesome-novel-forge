# -*- coding: utf-8 -*-
"""平台雷达的「当日快照」存储。

约定：采集快照统一落到 `<报告目录>/扫榜/<YYYYMMDD>/`（沿用 oh-story 的日期目录
与 `扫榜聚合.md` 约定，另放本项目的 `collection-manifest.json`）：

    <报告目录>/扫榜/<YYYYMMDD>/
    ├── 番茄男频阅读榜_全题材_<日期>.md      # L1 事实（原样复制）
    ├── ...                                  # 其余榜单
    ├── 扫榜聚合.md                            # aggregate-rank.js 的产物
    ├── collection-manifest.json              # L1 采集清单（含 skill 来源）
    ├── hot-sources-manifest.json             # L2/L3 补充来源清单
    └── hot-sources.md                         # L2/L3 结构化摘要

同一天内再次执行同一 profile 的任务时直接复用当日 L1 与 L2/L3 快照，不再重采；
跨天不复用（新的日期目录）。当天的坏快照（status != ok 或无事实文件）不视为
有效快照，允许当天重采并被新结果覆盖。
"""

from __future__ import annotations

import json
import pathlib
import shutil
from datetime import datetime

SNAPSHOT_DIRNAME = "扫榜"
L1_MANIFEST = "collection-manifest.json"
AGGREGATE_NAME = "扫榜聚合.md"
SUPPORT_MANIFEST = "hot-sources-manifest.json"
SUPPORT_DIGEST = "hot-sources.md"


def day_key(at: datetime | None = None) -> str:
    """本地日期键 YYYYMMDD（快照复用按它判定「当天」）。"""

    return (at or datetime.now().astimezone()).strftime("%Y%m%d")


def day_dir(report_dir, at: datetime | None = None) -> pathlib.Path:
    return pathlib.Path(report_dir) / SNAPSHOT_DIRNAME / day_key(at)


def current_day_dir(report_dir) -> pathlib.Path:
    return day_dir(report_dir)


# ---------------------------------------------------------------------------
# L1：榜单事实快照
# ---------------------------------------------------------------------------

def save_l1_snapshot(report_dir, manifest: dict, *, aggregate_path=None,
                     at: datetime | None = None) -> pathlib.Path:
    """把一次成功的 L1 采集存成当日快照，返回快照目录。"""

    target_dir = day_dir(report_dir, at)
    target_dir.mkdir(parents=True, exist_ok=True)
    stored = dict(manifest)
    fact_files = []
    for source in manifest.get("fact_files") or []:
        source_path = pathlib.Path(source)
        if not source_path.is_file():
            continue
        destination = target_dir / source_path.name
        if destination.resolve() != source_path.resolve():
            shutil.copy2(source_path, destination)
        fact_files.append(str(destination.resolve()))
    stored["fact_files"] = fact_files
    stored["snapshot_date"] = day_key(at)
    stored["snapshot_saved_at"] = datetime.now().astimezone().isoformat()
    if aggregate_path and pathlib.Path(aggregate_path).is_file():
        aggregate_destination = target_dir / AGGREGATE_NAME
        if aggregate_destination.resolve() != pathlib.Path(aggregate_path).resolve():
            shutil.copy2(aggregate_path, aggregate_destination)
        stored["aggregate_file"] = str(aggregate_destination.resolve())
    elif (target_dir / AGGREGATE_NAME).is_file():
        stored["aggregate_file"] = str((target_dir / AGGREGATE_NAME).resolve())
    (target_dir / L1_MANIFEST).write_text(
        json.dumps(stored, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return target_dir


def load_l1_snapshot(report_dir, profile_key: str, at: datetime | None = None) -> dict | None:
    """读取当日有效的 L1 快照；没有或无效时返回 None。"""

    target_dir = day_dir(report_dir, at)
    manifest_path = target_dir / L1_MANIFEST
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if manifest.get("status") != "ok":
        return None
    if manifest.get("profile") != profile_key:
        return None
    facts = manifest.get("fact_files") or []
    if not facts or not all(pathlib.Path(item).is_file() for item in facts):
        return None
    manifest["_snapshot_dir"] = str(target_dir.resolve())
    manifest["_snapshot_manifest"] = str(manifest_path.resolve())
    return manifest


def restore_l1_snapshot(snapshot: dict, raw_dir, log_dir=None) -> dict:
    """把当日 L1 快照复制进本次任务的 raw/，返回更新过路径的清单。"""

    raw_dir = pathlib.Path(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    restored = {k: v for k, v in snapshot.items() if not k.startswith("_")}
    fact_files = []
    for source in snapshot.get("fact_files") or []:
        source_path = pathlib.Path(source)
        destination = raw_dir / source_path.name
        shutil.copy2(source_path, destination)
        fact_files.append(str(destination.resolve()))
    restored["fact_files"] = fact_files
    restored["reused"] = True
    restored["reused_from"] = snapshot.get("_snapshot_manifest", "")
    restored["reused_at"] = datetime.now().astimezone().isoformat()
    restored["snapshot_collected_at"] = snapshot.get("finished_at", "")
    raw_dir.joinpath(L1_MANIFEST).write_text(
        json.dumps(restored, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return restored


# ---------------------------------------------------------------------------
# L2/L3：补充来源快照（hot_sources）
# ---------------------------------------------------------------------------

def save_support_snapshot(report_dir, work_dir, at: datetime | None = None) -> dict | None:
    """把 hot_sources 的原始响应与摘要存进当日快照。"""

    work_dir = pathlib.Path(work_dir)
    source_manifest_path = work_dir / "raw" / SUPPORT_MANIFEST
    if not source_manifest_path.is_file():
        return None
    manifest = json.loads(source_manifest_path.read_text(encoding="utf-8"))
    target_dir = day_dir(report_dir, at)
    target_dir.mkdir(parents=True, exist_ok=True)
    stored = dict(manifest)
    sources = []
    for item in manifest.get("sources") or []:
        entry = dict(item)
        file_path = pathlib.Path(entry.get("file") or "")
        if file_path.is_file():
            destination = target_dir / file_path.name
            if destination.resolve() != file_path.resolve():
                shutil.copy2(file_path, destination)
            entry["file"] = str(destination.resolve())
        sources.append(entry)
    stored["sources"] = sources
    digest_source = pathlib.Path(manifest.get("digest_file") or work_dir / "digests" / SUPPORT_DIGEST)
    digest_destination = target_dir / SUPPORT_DIGEST
    if digest_source.is_file():
        shutil.copy2(digest_source, digest_destination)
        stored["digest_file"] = str(digest_destination.resolve())
    stored["snapshot_date"] = day_key(at)
    stored["snapshot_saved_at"] = datetime.now().astimezone().isoformat()
    (target_dir / SUPPORT_MANIFEST).write_text(
        json.dumps(stored, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return stored


def load_support_snapshot(report_dir, at: datetime | None = None) -> dict | None:
    """读取当日 L2/L3 补充快照；只有 status 为 ok/partial 且摘要存在才有效。"""

    target_dir = day_dir(report_dir, at)
    manifest_path = target_dir / SUPPORT_MANIFEST
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if manifest.get("status") not in {"ok", "partial"}:
        return None
    digest = pathlib.Path(manifest.get("digest_file") or (target_dir / SUPPORT_DIGEST))
    if not digest.is_file():
        return None
    manifest["_snapshot_dir"] = str(target_dir.resolve())
    return {
        "manifest": manifest,
        "digest_path": str(digest.resolve()),
        "status": manifest.get("status"),
        "ok_count": manifest.get("ok_count"),
        "total_count": manifest.get("total_count"),
        "gaps": manifest.get("gaps") or [],
        "error": manifest.get("error") or "",
    }
