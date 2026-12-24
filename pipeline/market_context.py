"""可选现状分析参考：只读已生成的市场报告，不调用/修改采集或市场模块。"""

from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .store import ROOT


def market_report_library(max_reports: int = 24) -> list[dict[str, Any]]:
    """只读列出既有市场风向/平台雷达 Markdown 报告，不调用采集或生成。"""
    override = os.environ.get("PLATFORM_REPORT_DIR")
    roots = [Path(override)] if override else [ROOT.parent / "平台雷达", ROOT.parent / "风向报告"]
    found: list[Path] = []
    for base in roots:
        if not base.is_dir():
            continue
        for prefix in ("番茄小说热点风向报告_", "番茄长篇市场风向报告_", "番茄短篇市场风向报告_"):
            found.extend(base.glob(prefix + "*.md"))
    seen = set(); items = []
    for path in sorted(found, key=lambda p: (p.stat().st_mtime, p.name), reverse=True):
        if path in seen: continue
        seen.add(path)
        raw = path.read_bytes(); text = raw.decode("utf-8", errors="replace")
        title = next((line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("# ")), path.stem)
        kind = "市场风向" if path.name.startswith("番茄小说热点风向报告_") else "平台雷达"
        period_match = re.search(r"20\d\d-\d\d", path.name)
        items.append({"id": hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:24], "title": title, "kind": kind,
                      "name": path.name, "period": period_match.group(0) if period_match else None,
                      "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "content": text[:300000]})
        if len(items) >= max_reports: break
    return items


class ReportMarketContextProvider:
    def __init__(self, report_dir: Path | None = None, *, max_chars: int = 7000):
        self.report_dir = Path(report_dir or os.environ.get("PLATFORM_REPORT_DIR") or ROOT.parent / "平台雷达")
        self.max_chars = max_chars

    def latest(self) -> dict[str, Any] | None:
        if not self.report_dir.is_dir():
            return None
        candidates = list(self.report_dir.glob("番茄长篇市场风向报告_*.md"))
        if not candidates:
            return None
        # 同一报告期可能同时有正式版与历史 _oh-story_ 版本；以实际更新时间选最新。
        path = max(candidates, key=lambda p: p.stat().st_mtime)
        raw = path.read_bytes(); text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        title = next((line.lstrip("# ").strip() for line in lines if line.startswith("# ")), path.stem)
        start = next((i for i, line in enumerate(lines) if re.match(r"^##\s+(?:扫榜结论|核心结论)", line)), None)
        if start is None:
            return None
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        section = "\n".join(lines[start:end]).strip()
        truncated = len(section) > self.max_chars
        if truncated:
            if self.max_chars <= 2400:
                section = section[: self.max_chars] + "\n……（截断，详见原报告）"
            else:
                section = section[: self.max_chars - 2200] + "\n\n……（中间有截断，详见原报告）……\n\n" + section[-2000:]
        date_match = re.search(r"(20\d\d)-(\d\d)", path.name)
        period = "-".join(date_match.groups()) if date_match else None
        return {
            "provider": "platform-radar-markdown", "title": title, "path": str(path.resolve()),
            "report_period": period, "sha256": hashlib.sha256(raw).hexdigest(),
            "section": "现状结论", "excerpt": section, "excerpt_truncated": truncated,
            "source_modified_at": datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
            "usage": "仅作本期现状和待验证方向参考；不得改写为涨跌趋势或平台承诺",
        }
