# -*- coding: utf-8 -*-
"""L1 榜单事实的确定性统计 → CSV。

模型的强项是分析与归纳，不是心算。本模块只读 oh-story 采集出的 L1 榜单
Markdown，用脚本把「本数、在读中位/均值/分位、字数中位、阈值计数、字段
完整性、标签频次、分榜中位对照」全部算好写成 CSV，供报告阶段直接引用。

- 输入：`collection-manifest.json` 的 `fact_files`（L1 原始榜单 md）
- 输出：`<work_dir>/digests/stats/*.csv` + README.md（列说明）
- 所有口径单位均为「万」（`*_wan`），分母为 n；没有外部来源参与计算。
"""

from __future__ import annotations

import csv
import math
import pathlib
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime

PLATFORM_RE = re.compile(r"^#\s*[^·\n]+\s*·\s*(.+?)\s*·\s*全\s*\d+\s*题材")
CATEGORY_RE = re.compile(r"^##\s+(.+?)\s*—\s*\d+\s*本")
TITLE_RE = re.compile(r"^###\s+#(\d+)\s+(.*)$")
CHANNEL_RE = re.compile(r"channel=(\d+).*?type=(\d+)")
READS_RE = re.compile(r"([\d.]+)\s*(万)?\s*在读")
WORDS_RE = re.compile(r"([\d.]+)\s*(万)?\s*字")
STATUS_WORDS = ("连载中", "已完结", "完结", "未知")
TAG_SPLIT_RE = re.compile(r"[、，,＋+｜|/／]+")
TAG_PREFIX = "**标签：**"
UNRESOLVED = "（标题待解析）"

BUCKETS = (
    ("30万字以下", lambda w: w is not None and w < 30),
    ("30-50万字", lambda w: w is not None and 30 <= w < 50),
    ("50-100万字", lambda w: w is not None and 50 <= w < 100),
    ("100-200万字", lambda w: w is not None and 100 <= w < 200),
    ("200万字以上", lambda w: w is not None and w >= 200),
)

THRESHOLDS = (10, 18, 20, 30)


def _wan_number(number_text: str, unit: str | None) -> float | None:
    try:
        value = float(number_text)
    except (TypeError, ValueError):
        return None
    if unit == "万":
        return value
    return value / 10000.0


def _header_info(text: str, path: pathlib.Path) -> tuple[str, str, str]:
    """返回 (board, channel, kind)：如 男频阅读榜 / 男频 / 阅读榜。"""

    channel = ""
    kind = ""
    m = CHANNEL_RE.search(text)
    if m:
        channel = "男频" if m.group(1) == "1" else "女频"
        kind = "阅读榜" if m.group(2) == "2" else "新书榜"
    if not channel or not kind:
        first = text.splitlines()[0] if text.splitlines() else ""
        m2 = PLATFORM_RE.match(first)
        name = m2.group(1) if m2 else path.stem
        for ch in ("男频", "女频"):
            if ch in name:
                channel = ch
                break
        for k in ("阅读榜", "新书榜"):
            if k in name:
                kind = k
                break
        if not channel:
            channel = "男频" if "男" in path.name else ("女频" if "女" in path.name else "未知")
        if not kind:
            kind = "阅读榜" if "阅读" in path.name else ("新书榜" if "新书" in path.name else "未知")
    return f"{channel}{kind}", channel, kind


def parse_board_file(path) -> dict:
    """解析一份 L1 榜单 Markdown（oh-story / 本项目格式兼容）。"""

    path = pathlib.Path(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    board, channel, kind = _header_info(text, path)
    books: list[dict] = []
    category = ""
    current: dict | None = None
    in_intro = False

    def flush():
        nonlocal current, in_intro
        if current is not None:
            intro = " ".join(current.pop("intro_parts", [])).strip()
            current["intro"] = intro[:180]
            books.append(current)
        current = None
        in_intro = False

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        m = CATEGORY_RE.match(line)
        if m:
            flush()
            category = m.group(1).strip()
            continue
        m = TITLE_RE.match(line)
        if m:
            flush()
            current = {
                "board": board, "channel": channel, "kind": kind,
                "category": category, "rank": int(m.group(1)),
                "title": m.group(2).strip(),
                "author": "", "status": "", "reads_wan": None, "words_wan": None,
                "tags": "", "book_id": "", "intro_present": False, "intro_parts": [],
            }
            continue
        if current is None:
            continue
        if line.startswith("**简介**"):
            in_intro = True
            continue
        if in_intro:
            if line.startswith("#"):
                in_intro = False
            else:
                if line.strip():
                    current["intro_present"] = True
                    current["intro_parts"].append(line.strip())
                continue
        if line.startswith(TAG_PREFIX):
            current["tags"] = line[len(TAG_PREFIX):].strip()
            continue
        if line.startswith("**bookId：**"):
            current["book_id"] = line.split("：", 1)[-1].strip()
            continue
        if line.startswith("**") or not line:
            continue
        # 元信息行：*作者 · 题材 · 状态 · 在读 · 字数*
        if line.startswith("*") and line.endswith("*") and "·" in line:
            inner = line.strip("*").strip()
            parts = [part.strip() for part in inner.split("·")]
            if parts:
                current["author"] = parts[0] or "未知"
            for part in parts[1:]:
                if part in STATUS_WORDS:
                    current["status"] = part
            mr = READS_RE.search(inner)
            if mr:
                current["reads_wan"] = _wan_number(mr.group(1), mr.group(2))
            mw = WORDS_RE.search(inner)
            if mw:
                current["words_wan"] = _wan_number(mw.group(1), mw.group(2))
            continue
    flush()
    return {"path": str(path), "board": board, "channel": channel, "kind": kind, "books": books}


def _quantile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return s[f]
    return s[f] + (s[c] - s[f]) * (k - f)


def _r(value, digits: int = 2):
    if value is None:
        return ""
    return round(value + 0.0, digits)


def _base_stats(books: list[dict]) -> dict:
    reads = [b["reads_wan"] for b in books if b.get("reads_wan") is not None]
    words = [b["words_wan"] for b in books if b.get("words_wan") is not None]
    return {
        "n": len(books),
        "reads_median_wan": _r(statistics.median(reads)) if reads else "",
        "reads_mean_wan": _r(statistics.mean(reads)) if reads else "",
        "reads_p25_wan": _r(_quantile(reads, 0.25)),
        "reads_p75_wan": _r(_quantile(reads, 0.75)),
        "reads_min_wan": _r(min(reads)) if reads else "",
        "reads_max_wan": _r(max(reads)) if reads else "",
        "words_median_wan": _r(statistics.median(words)) if words else "",
        "words_mean_wan": _r(statistics.mean(words)) if words else "",
        "words_p25_wan": _r(_quantile(words, 0.25)),
        "words_p75_wan": _r(_quantile(words, 0.75)),
        "serial": sum(1 for b in books if b.get("status") == "连载中"),
        "completed": sum(1 for b in books if b.get("status") in ("已完结", "完结")),
        "status_unknown": sum(1 for b in books if b.get("status") not in ("连载中", "已完结", "完结")),
        "tag_present": sum(1 for b in books if (b.get("tags") or "").strip()),
        "tag_missing": sum(1 for b in books if not (b.get("tags") or "").strip()),
        "intro_present": sum(1 for b in books if b.get("intro_present")),
    } | {f"reads_ge_{t}w": sum(1 for v in reads if v >= t) for t in THRESHOLDS}


def _scopes(all_books: list[dict], boards: list[dict]) -> list[tuple[str, list[dict]]]:
    out = [("全部", all_books),
           ("阅读榜合计", [b for b in all_books if b["kind"] == "阅读榜"]),
           ("新书榜合计", [b for b in all_books if b["kind"] == "新书榜"]),
           ("男频合计", [b for b in all_books if b["channel"] == "男频"]),
           ("女频合计", [b for b in all_books if b["channel"] == "女频"])]
    out += [(b["board"], b["books"]) for b in boards]
    return out


SUMMARY_FIELDS = ["scope", "n", "reads_median_wan", "reads_mean_wan", "reads_p25_wan",
                  "reads_p75_wan", "reads_min_wan", "reads_max_wan", "words_median_wan",
                  "words_mean_wan", "words_p25_wan", "words_p75_wan", "serial", "completed",
                  "status_unknown", "tag_present", "tag_missing", "intro_present",
                  "reads_ge_10w", "reads_ge_18w", "reads_ge_20w", "reads_ge_30w"]

CATEGORY_FIELDS = ["group", "channel", "category", "n", "reads_median_wan", "reads_mean_wan",
                   "reads_p25_wan", "reads_p75_wan", "reads_min_wan", "reads_max_wan",
                   "words_median_wan", "words_min_wan", "words_max_wan", "serial", "completed",
                   "tag_missing", "reads_ge_10w", "reads_ge_18w", "reads_ge_20w", "reads_ge_30w",
                   "top1_title", "top1_author", "top1_reads_wan", "top1_words_wan"]


def _category_row(group: str, channel: str, category: str, books: list[dict]) -> dict:
    row = {"group": group, "channel": channel, "category": category}
    row |= _base_stats(books)
    words = [b["words_wan"] for b in books if b.get("words_wan") is not None]
    row["words_min_wan"] = _r(min(words)) if words else ""
    row["words_max_wan"] = _r(max(words)) if words else ""
    ranked = sorted([b for b in books if b.get("reads_wan") is not None],
                    key=lambda b: b["reads_wan"], reverse=True)
    if ranked:
        top = ranked[0]
        row |= {"top1_title": top["title"], "top1_author": top["author"],
                "top1_reads_wan": _r(top["reads_wan"]), "top1_words_wan": _r(top["words_wan"])}
    return row


def _channel_label(books: list[dict]) -> str:
    channels = {b["channel"] for b in books}
    if len(channels) == 1:
        return next(iter(channels))
    if channels == {"男频", "女频"}:
        return "双频"
    return "/".join(sorted(channels))


def _write_csv(path: pathlib.Path, fields: list[str], rows: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _write_analysis_brief(out_dir: pathlib.Path, all_books: list[dict]) -> pathlib.Path:
    """把全量数字与各题材代表作/简介摘录压成一份可直接阅读的分析简报。"""

    def read(name):
        with open(out_dir / name, encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    summary = read("summary.csv")
    pivot = read("category_pivot.csv")
    tags = read("tag_frequency.csv")
    lines = [
        "# 平台雷达 L1 分析简报（脚本生成，确定性）",
        "",
        f"- 生成时间：{datetime.now().astimezone().isoformat(timespec='seconds')}；来源：{len(all_books)} 条 L1 官方榜单样本。",
        "- 所有数字来自 `digests/stats/*.csv`，是本报告的唯一数字真源；直接引用，不要心算。单位：万。",
        "- 本简报已包含：总体/分榜统计、题材全样本与分榜中位、每题材 Top 代表作与新书高位作品、标签频次 Top 20、以及这些作品的标签与简介摘录。",
        "- 先整读本简报，再按需查 CSV 核对；不要逐条重读 4 份原始榜单（除非核对某个作品的完整简介）。",
        "",
        "## 1. 总体与分榜（summary.csv）",
        "",
        "| 范围 | n | 在读中位 | 在读均值 | P25 | P75 | 最小 | 最大 | 字数中位 | 连载 | 完结 | 有标签 | 缺标签 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in summary:
        lines.append("| " + " | ".join(str(r.get(k, "")) for k in (
            "scope", "n", "reads_median_wan", "reads_mean_wan", "reads_p25_wan", "reads_p75_wan",
            "reads_min_wan", "reads_max_wan", "words_median_wan", "serial", "completed",
            "tag_present", "tag_missing")) + " |")
    lines += [
        "",
        "## 2. 题材总表（category_pivot.csv，按全样本在读中位降序）",
        "",
        "| 频道 | 题材 | n | 全样本中位 | 阅读榜中位 | 新书榜中位 | 字数中位 | 全样本最高在读代表作（万） |",
        "|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for r in pivot:
        lines.append("| " + " | ".join([
            r["channel"], r["category"], r["n_all"], r["reads_median_all_wan"],
            r["reads_median_read_wan"] or "缺失", r["reads_median_new_wan"] or "缺失",
            r["words_median_all_wan"], f"《{r['top_book_all']}》（{r['top_book_all_reads_wan']}）",
        ]) + " |")
    lines += [
        "",
        "## 3. 各题材代表作与简介证据（Top3 全样本 + Top2 新书）",
        "",
        "> 下列在读/字数为作品级事实，标签与简介转自原始榜单（截断）；完整简介可查 raw 或 books.csv。",
        "",
    ]
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for b in all_books:
        by_cat[b["category"]].append(b)

    def _book_line(b, prefix):
        reads = f"{b['reads_wan']:.2f}" if b.get("reads_wan") is not None else "?"
        words = f"{b['words_wan']:.2f}" if b.get("words_wan") is not None else "?"
        tags = (b.get("tags") or "").replace("|", "／")[:70]
        intro = (b.get("intro") or "").replace("|", "／").replace("\n", " ")[:120]
        return (f"- {prefix}《{b['title']}》｜{b.get('author', '')}｜{reads} 万在读｜{words} 万字｜"
                f"{b.get('status', '')}｜标签：{tags or '（无）'}｜简介：{intro or '（无）'}")

    for r in pivot:
        cat = r["category"]
        books = by_cat.get(cat, [])
        ranked = sorted([b for b in books if b.get("reads_wan") is not None],
                        key=lambda b: b["reads_wan"], reverse=True)
        new_ranked = sorted([b for b in ranked if b["kind"] == "新书榜"],
                            key=lambda b: b["reads_wan"], reverse=True)
        lines.append(f"### {r['channel']}·{cat}（n={r['n_all']}；全样本 {r['reads_median_all_wan']} 万；"
                     f"阅读 {r['reads_median_read_wan'] or '缺失'} 万；新书 {r['reads_median_new_wan'] or '缺失'} 万；"
                     f"字数中位 {r['words_median_all_wan']} 万）")
        for i, b in enumerate(ranked[:3], start=1):
            lines.append(_book_line(b, f"全样本#{i} "))
        new_titles = {b["title"] for b in ranked[:3]}
        for i, b in enumerate([b for b in new_ranked if b["title"] not in new_titles][:2], start=1):
            lines.append(_book_line(b, f"新书#{i} "))
        lines.append("")
    lines += [
        "## 4. 标签频次 Top 20（全部已标注样本；完整见 tag_frequency.csv）",
        "",
        "- 已标注作品数见 summary.csv 的 tag_present；缺失数见 tag_missing。",
    ]
    all_tags = [r for r in tags if r["scope"] == "全部"][:20]
    lines.append("- " + "；".join(f"{r['tag']} {r['count']}" for r in all_tags))
    lines += [
        "",
        "## 5. 更多明细",
        "",
        "- 逐条全量榜单（含 tags、book_id、排名）：`books.csv`",
        "- 分榜/全样本的题材统计（含分位、阈值计数、top1）：`category_stats.csv`",
        "- 字段完整性：`data_quality.csv`；字数区间分布：`word_buckets.csv`",
    ]
    path = out_dir / "analysis_brief.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def build_l1_stats(fact_files, out_dir) -> dict:
    """解析 L1 榜单并产出 CSV 数据集，返回 {"dir", "files", "books", "boards"}。"""

    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    boards = [parse_board_file(path) for path in fact_files or []]
    boards = [b for b in boards if b["books"]]
    all_books = [b for bd in boards for b in bd["books"]]

    files: dict[str, str] = {}

    # 1) summary.csv —— 总体 / 阅读榜 / 新书榜 / 男频 / 女频 / 各榜单
    rows = []
    for scope, books in _scopes(all_books, boards):
        rows.append({"scope": scope} | _base_stats(books))
    path = out_dir / "summary.csv"
    _write_csv(path, SUMMARY_FIELDS, rows)
    files["summary"] = str(path)

    # 2) category_stats.csv —— group=全样本（按题材合并所有榜单/频道）与各榜单（分榜）
    rows = []
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for b in all_books:
        by_cat[b["category"]].append(b)
    for cat, books in by_cat.items():
        rows.append(_category_row("全样本", _channel_label(books), cat, books))
    for bd in boards:
        per_cat: dict[str, list[dict]] = defaultdict(list)
        for b in bd["books"]:
            per_cat[b["category"]].append(b)
        for cat, books in per_cat.items():
            rows.append(_category_row(bd["board"], bd["channel"], cat, books))
    path = out_dir / "category_stats.csv"
    _write_csv(path, CATEGORY_FIELDS, rows)
    files["category_stats"] = str(path)

    # 3) category_pivot.csv —— 每个题材的 阅读榜中位 / 新书榜中位 对照
    pivot_rows = []
    for cat, books in by_cat.items():
        read_books = [b for b in books if b["kind"] == "阅读榜"]
        new_books = [b for b in books if b["kind"] == "新书榜"]
        rr = [b["reads_wan"] for b in read_books if b.get("reads_wan") is not None]
        nr = [b["reads_wan"] for b in new_books if b.get("reads_wan") is not None]
        top = max(books, key=lambda b: b.get("reads_wan") or -1)
        pivot_rows.append({
            "channel": _channel_label(books), "category": cat,
            "n_all": len(books),
            "reads_median_all_wan": _r(statistics.median([b["reads_wan"] for b in books if b.get("reads_wan") is not None])),
            "n_read": len(read_books),
            "reads_median_read_wan": _r(statistics.median(rr)) if rr else "",
            "n_new": len(new_books),
            "reads_median_new_wan": _r(statistics.median(nr)) if nr else "",
            "words_median_all_wan": _r(statistics.median([b["words_wan"] for b in books if b.get("words_wan") is not None])),
            "top_book_all": top["title"], "top_book_all_reads_wan": _r(top.get("reads_wan")),
        })
    pivot_rows.sort(key=lambda r: (r["reads_median_all_wan"] if r["reads_median_all_wan"] != "" else 0), reverse=True)
    path = out_dir / "category_pivot.csv"
    _write_csv(path, ["channel", "category", "n_all", "reads_median_all_wan", "n_read",
                      "reads_median_read_wan", "n_new", "reads_median_new_wan",
                      "words_median_all_wan", "top_book_all", "top_book_all_reads_wan"], pivot_rows)
    files["category_pivot"] = str(path)

    # 4) data_quality.csv —— 字段完整性、状态、标签、简介
    quality_rows = []
    for scope, books in _scopes(all_books, boards):
        quality_rows.append({
            "scope": scope, "n": len(books),
            "title_ok": sum(1 for b in books if b.get("title") and UNRESOLVED not in b["title"]),
            "author_ok": sum(1 for b in books if b.get("author") and b["author"] != "未知"),
            "category_ok": sum(1 for b in books if b.get("category")),
            "reads_ok": sum(1 for b in books if b.get("reads_wan") is not None),
            "words_ok": sum(1 for b in books if b.get("words_wan") is not None),
            "status_ok": sum(1 for b in books if b.get("status") in ("连载中", "已完结", "完结")),
            "tag_present": sum(1 for b in books if (b.get("tags") or "").strip()),
            "tag_missing": sum(1 for b in books if not (b.get("tags") or "").strip()),
            "intro_present": sum(1 for b in books if b.get("intro_present")),
        })
    path = out_dir / "data_quality.csv"
    _write_csv(path, ["scope", "n", "title_ok", "author_ok", "category_ok", "reads_ok",
                      "words_ok", "status_ok", "tag_present", "tag_missing", "intro_present"], quality_rows)
    files["data_quality"] = str(path)

    # 5) word_buckets.csv —— 字数分布
    bucket_rows = []
    for scope, books in _scopes(all_books, boards):
        words = [b["words_wan"] for b in books if b.get("words_wan") is not None]
        for label, pred in BUCKETS:
            n = sum(1 for w in words if pred(w))
            bucket_rows.append({"scope": scope, "bucket": label, "n": n,
                                "pct": round(n / len(words) * 100, 1) if words else ""})
    path = out_dir / "word_buckets.csv"
    _write_csv(path, ["scope", "bucket", "n", "pct"], bucket_rows)
    files["word_buckets"] = str(path)

    # 6) tag_frequency.csv —— 标签频次（对已标注样本）
    tag_rows = []
    for scope, books in _scopes(all_books, boards):
        counter = Counter()
        for b in books:
            for tag in TAG_SPLIT_RE.split(b.get("tags") or ""):
                tag = tag.strip()
                if tag:
                    counter[tag] += 1
        for tag, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])):
            tag_rows.append({"scope": scope, "tag": tag, "count": n,
                             "tagged_books": sum(1 for b in books if (b.get("tags") or "").strip())})
    path = out_dir / "tag_frequency.csv"
    _write_csv(path, ["scope", "tag", "count", "tagged_books"], tag_rows)
    files["tag_frequency"] = str(path)

    # 7) category_top_books.csv —— 每题材按在读排序的前 5 本（分榜 + 全样本）
    top_rows = []
    groups: list[tuple[str, str, str, list[dict]]] = []
    for cat, books in by_cat.items():
        groups.append(("全样本", _channel_label(books), cat, books))
    for bd in boards:
        per_cat: dict[str, list[dict]] = defaultdict(list)
        for b in bd["books"]:
            per_cat[b["category"]].append(b)
        for cat, books in per_cat.items():
            groups.append((bd["board"], bd["channel"], cat, books))
    for group, channel, cat, books in groups:
        ranked = sorted([b for b in books if b.get("reads_wan") is not None],
                        key=lambda b: b["reads_wan"], reverse=True)[:5]
        for i, b in enumerate(ranked, start=1):
            top_rows.append({"group": group, "channel": channel, "category": cat, "rank": i,
                             "title": b["title"], "author": b["author"],
                             "reads_wan": _r(b.get("reads_wan")), "words_wan": _r(b.get("words_wan")),
                             "status": b.get("status", ""), "tags": b.get("tags", "")})
    path = out_dir / "category_top_books.csv"
    _write_csv(path, ["group", "channel", "category", "rank", "title", "author", "reads_wan",
                      "words_wan", "status", "tags"], top_rows)
    files["category_top_books"] = str(path)

    # 8) books.csv —— 全量逐条榜单（便于子代理快速检索作品细节，不用反复读 raw）
    books_rows = [{
        "board": b["board"], "channel": b["channel"], "kind": b["kind"],
        "category": b["category"], "rank": b["rank"], "title": b["title"],
        "author": b["author"], "status": b.get("status", ""),
        "reads_wan": _r(b.get("reads_wan")), "words_wan": _r(b.get("words_wan")),
        "tags": b.get("tags", ""), "book_id": b.get("book_id", ""),
    } for b in all_books]
    path = out_dir / "books.csv"
    _write_csv(path, ["board", "channel", "kind", "category", "rank", "title", "author",
                      "status", "reads_wan", "words_wan", "tags", "book_id"], books_rows)
    files["books"] = str(path)

    # 9) analysis_brief.md —— 全量数字 + 各题材代表作/简介摘录（给模型先整读）
    brief_path = _write_analysis_brief(out_dir, all_books)
    files["analysis_brief"] = str(brief_path)

    readme = out_dir / "README.md"
    readme.write_text(
        "# L1 统计 CSV（脚本生成，确定性）\n\n"
        "- 生成时间：%s\n- 来源：本轮 L1 官方榜单事实（%d 份榜单、%d 本书）\n\n"
        "所有 `*_wan` 单位均为「万」（在读/字数），由脚本从原始榜单逐条解析后计算；"
        "百分位 p25/p75 用线性插值。`reads_ge_10w` 等为「在读 ≥ 10 万」的本数。\n\n"
        "| 文件 | 内容 |\n|---|---|\n"
        "| summary.csv | 全部 / 阅读榜合计 / 新书榜合计 / 男频合计 / 女频合计 / 各榜单的 n、在读与字数中位均值分位、状态、标签、阈值计数 |\n"
        "| category_stats.csv | 每个题材：group=全样本（跨榜单合并，双频合并）或 group=<榜单名>（分榜，如 男频阅读榜）；含分位、阈值计数、top1 |\n"
        "| category_pivot.csv | 每个题材的 全样本中位 / 阅读榜中位 / 新书榜中位 对照（本表用于分榜中位，勿自算） |\n"
        "| data_quality.csv | 字段完整性（标题/作者/题材/在读/字数/状态/标签/简介） |\n"
        "| word_buckets.csv | 各范围的字数区间分布（n、pct） |\n"
        "| tag_frequency.csv | 各范围的标签频次（仅已标注样本；tag_missing 见 summary） |\n"
        "| category_top_books.csv | 各题材按在读前 5（全样本与分榜） |\n"
        "| books.csv | 全量逐条榜单（榜单/频道/题材/排名/书名/作者/状态/在读/字数/标签/bookId） |\n\n"
        "**首选整读 `analysis_brief.md`**：把总体/分榜统计、题材全样本与分榜中位、每题材 Top 代表作与新书高位作品、标签频次 Top 20 以及标签/简介摘录打包成一份，可直接支撑写作；数字仍以 CSV 为准。\n\n"
        "报告中的任何具体数字都应直接引用这些 CSV；不要自行心算或估算。\n"
        % (datetime.now().astimezone().isoformat(timespec="seconds"), len(boards), len(all_books)),
        encoding="utf-8",
    )
    files["readme"] = str(readme)

    return {"dir": str(out_dir), "files": files, "books": len(all_books),
            "boards": [bd["board"] for bd in boards],
            "board_books": {bd["board"]: len(bd["books"]) for bd in boards}}
