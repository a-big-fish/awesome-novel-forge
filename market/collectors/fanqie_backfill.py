# -*- coding: utf-8 -*-
"""回填扫榜结果里未解析的书名。

oh-story 的采集脚本通过浏览器抓详情页明文；当详情页返回空正文时，条目只剩
榜单字段，书名显示为 `（标题待解析）`。这些条目在 md 里带 bookId，因此可以：

1. 用 bookId 从榜单页的 SSR 数据里取回同一本书的私用区（PUA）文本；
2. 用随 skill 携带的字体对照表解码（先校验榜单字体地址与 SHA-256）；
3. 就地补回书名与作者，并标注来源。

本模块只在**产出物**上工作，不修改 oh-story 的任何文件。原文件先备份。
"""

from __future__ import annotations

import json
import pathlib
import re
from datetime import datetime

from market.cancellation import check_cancelled
from market.skill_source import font_map_path
from market.collectors.fanqie import (
    _decode_rank_title,
    _extract_initial_state,
    _fetch_text,
    _load_rank_font_map,
    _rank_books,
    _rank_categories,
)

UNRESOLVED = "（标题待解析）"
BACKFILL_MARK = "**标题来源：** 榜单字体对照表回填（详情页不可用）"
SEED_CATEGORY = {"1": "1141", "0": "1139"}
HEADER_RE = re.compile(r"频道参数：channel=(\d+)，type=(\d+)")
BOOK_ID_RE = re.compile(r"^\*\*bookId：\*\*\s*(\d+)\s*$")
HEADING_RE = re.compile(r"^### #(\d+)\s+(.*)$")
INFO_RE = re.compile(r"^\*(.*?)\s*·\s*(.*)$")


def _font_map() -> dict[str, str]:
    table = json.loads(font_map_path().read_text(encoding="utf-8"))
    return {chr(int(code, 16)): char for code, char in table["mapping"].items()}


def _collect_rank_records(channel: str, rank_type: str, *, on_event=None,
                          cancel_event=None) -> tuple[dict[str, dict], str]:
    """按题材抓回榜单 SSR 数据，返回 bookId → 私用区记录。字体校验失败则报错。"""

    seed = SEED_CATEGORY.get(channel, "1141")
    seed_page = _fetch_text(f"https://fanqienovel.com/rank/{channel}_{rank_type}_{seed}")
    categories = _rank_categories(_extract_initial_state(seed_page), channel) or [{"id": seed, "name": "入口题材"}]
    font_map = _load_rank_font_map(seed_page)  # 地址或哈希不符时抛错，调用方决定是否继续
    records: dict[str, dict] = {}
    for index, category in enumerate(categories, start=1):
        check_cancelled(cancel_event)
        if on_event:
            on_event(f"回填：读取题材 {index}/{len(categories)} {category['name']}")
        try:
            page = _fetch_text(f"https://fanqienovel.com/rank/{channel}_{rank_type}_{category['id']}")
        except Exception as exc:
            if on_event:
                on_event(f"回填：题材 {category['name']} 读取失败 {exc}")
            continue
        for book in _rank_books(_extract_initial_state(page), 200):
            records.setdefault(book["bookId"], book)
    return records, font_map


def _patch_file(path: pathlib.Path, decoded: dict[str, tuple[str, str, str]],
                *, apply: bool) -> dict:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    current_category = ""
    filled = 0
    for index, line in enumerate(lines):
        stripped = line.rstrip("\r\n")
        if stripped.startswith("## "):
            current_category = stripped[3:].split("—")[0].strip()
            continue
        heading = HEADING_RE.match(stripped)
        if not heading or UNRESOLVED not in heading.group(2):
            continue
        # 向后找 bookId
        book_id = ""
        book_line = -1
        for probe in range(index + 1, min(index + 8, len(lines))):
            match = BOOK_ID_RE.match(lines[probe].rstrip("\r\n"))
            if match:
                book_id, book_line = match.group(1), probe
                break
        if not book_id or book_id not in decoded:
            continue
        title, author, abstract = decoded[book_id]
        if not title:
            continue
        ending = "\r\n" if line.endswith("\r\n") else "\n"
        lines[index] = f"### #{heading.group(1)} {title}{ending}"
        if index + 1 < len(lines):
            info = INFO_RE.match(lines[index + 1].rstrip("\r\n"))
            if info:
                category = current_category or info.group(2)
                lines[index + 1] = f"*{author} · {category} · {info.group(2)}{ending}"
        # 在作品页行之后补来源标注与简介
        insert_at = book_line + 1
        while insert_at < len(lines) and not lines[insert_at].strip():
            insert_at += 1
        block = [BACKFILL_MARK]
        if abstract:
            block += ["", "**简介**", "", abstract.replace("\n", " ")]
        lines[insert_at:insert_at] = [item + ending for item in block] + [ending]
        filled += 1

    updated = "".join(lines)
    total = updated.count("### #")
    remaining = updated.count(UNRESOLVED)
    resolved = total - remaining
    updated = re.sub(r"^- 标题解析：.*$", f"- 标题解析：成功 {resolved} / 共 {total}",
                     updated, flags=re.M)
    quality = "[OK]" if total and resolved / total >= 0.5 else "[标题解析异常]"
    updated = re.sub(r"^- 数据质量：.*$", f"- 数据质量：{quality}", updated, flags=re.M)

    if apply and filled:
        backup = path.with_suffix(path.suffix + ".before-backfill.bak")
        if not backup.exists():
            backup.write_text(text, encoding="utf-8")
        path.write_text(updated, encoding="utf-8")
    return {"file": str(path), "filled": filled, "total": total, "remaining": remaining}


def backfill_missing_titles(work_dir, *, on_event=None, apply: bool = True,
                            cancel_event=None) -> dict:
    """回填 `raw/` 下所有扫榜 md 里未解析的书名。"""

    work_dir = pathlib.Path(work_dir)
    raw_dir = work_dir / "raw"
    search_root = raw_dir if raw_dir.exists() else work_dir
    targets = sorted(search_root.rglob("*.md"))
    result = {
        "generated_at": datetime.now().astimezone().isoformat(),
        "applied": apply,
        "font_map": "",
        "font_verified": False,
        "records_loaded": {},
        "errors": [],
        "files": [],
        "filled_total": 0,
    }
    if not targets:
        result["errors"].append(f"{raw_dir} 下没有待处理的 md")
        return result

    try:
        font_map = _font_map()
        result["font_map"] = str(font_map_path())
    except Exception as exc:
        result["errors"].append(f"字体对照表不可用：{exc}")
        return result

    record_cache: dict[str, dict[str, dict]] = {}
    for path in targets:
        text = path.read_text(encoding="utf-8")
        if UNRESOLVED not in text:
            result["files"].append({"file": str(path), "filled": 0, "skipped": "无待解析条目"})
            continue
        header = HEADER_RE.search(text)
        if not header:
            result["files"].append({"file": str(path), "filled": 0, "skipped": "缺少频道参数"})
            continue
        key = f"{header.group(1)}-{header.group(2)}"
        if key not in record_cache:
            try:
                records, _verified = _collect_rank_records(
                    header.group(1), header.group(2),
                    on_event=on_event, cancel_event=cancel_event,
                )
            except Exception as exc:
                result["errors"].append(f"{path.name}: 榜单回读失败 {exc}")
                continue
            record_cache[key] = records
            result["records_loaded"][key] = len(records)
            result["font_verified"] = True

        decoded: dict[str, tuple[str, str, str]] = {}
        for book_id, book in record_cache[key].items():
            title = _decode_rank_title(book.get("rank_title", ""), font_map)
            if not title:
                continue
            decoded[book_id] = (
                title,
                _decode_rank_title(book.get("rank_author", ""), font_map) or "未知",
                _decode_rank_title(book.get("rank_abstract", ""), font_map),
            )
        result["files"].append(_patch_file(path, decoded, apply=apply))

    result["filled_total"] = sum(item.get("filled", 0) for item in result["files"])
    return result


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="回填扫榜 md 里未解析的番茄书名（只改产出物，不动 oh-story）")
    parser.add_argument("work_dir", type=pathlib.Path, help="含 raw 子目录的任务工作目录")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写文件")
    args = parser.parse_args()
    report = backfill_missing_titles(args.work_dir, on_event=print, apply=not args.dry_run)
    print(json.dumps({k: v for k, v in report.items() if k != "files"}, ensure_ascii=False, indent=2))
    for item in report["files"]:
        print(" ", item)


if __name__ == "__main__":
    main()
