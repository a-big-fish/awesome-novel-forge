from __future__ import annotations

import html as html_lib
import hashlib
import gzip
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from market.cancellation import JobCancelled, check_cancelled, terminate_process_tree
from market.skill_source import font_map_path


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0 Safari/537.36"
)


def _rank_font_url(page: str) -> str:
    match = re.search(r"https://[^\s\"']+\.otf", page)
    return match.group(0) if match else ""


def _load_rank_font_map(page: str) -> dict[str, str]:
    """仅在榜单字体与已核验对照表一致时启用私用区解码。"""
    font_url = _rank_font_url(page)
    if not font_url:
        raise ValueError("榜单页未提供 .otf 字体地址")
    table = json.loads(font_map_path().read_text(encoding="utf-8"))
    if font_url != table["font_url"]:
        raise ValueError(f"榜单字体地址已变化: {font_url}")
    request = Request(font_url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=25) as response:
        font_bytes = response.read(1024 * 1024)
    if hashlib.sha256(font_bytes).hexdigest() != table["sha256"]:
        raise ValueError("榜单字体内容已变化，对照表未启用")
    return {chr(int(code, 16)): value for code, value in table["mapping"].items()}


def _decode_rank_title(value: str, font_map: dict[str, str]) -> str:
    decoded = []
    for char in str(value or ""):
        if 0xE000 <= ord(char) <= 0xF8FF:
            if char not in font_map:
                return ""
            decoded.append(font_map[char])
        else:
            decoded.append(char)
    return "".join(decoded).strip()


def _write_unresolved_snapshot(raw_dir: pathlib.Path, board_key: str, category: dict,
                               rank_url: str, page: str, book: dict, detail: dict,
                               decode_error: str, fact_file: pathlib.Path) -> pathlib.Path:
    """保留失败时的榜单原文和字体，供离线重解析；同一题材只保存一份页面。"""
    folder = raw_dir / "unresolved" / f"{board_key}-{category['id']}"
    folder.mkdir(parents=True, exist_ok=True)
    page_path = folder / "rank-page.html.gz"
    if not page_path.exists():
        with gzip.open(page_path, "wt", encoding="utf-8") as output:
            output.write(page)

    font_url = _rank_font_url(page)
    font_path = folder / "rank-font.otf"
    font_error_path = folder / "rank-font-error.txt"
    font_hash = ""
    font_error = ""
    if font_url:
        try:
            if font_error_path.exists() and not font_path.exists():
                font_error = font_error_path.read_text(encoding="utf-8")
            elif not font_path.exists():
                request = Request(font_url, headers={"User-Agent": USER_AGENT})
                with urlopen(request, timeout=25) as response:
                    font_bytes = response.read(1024 * 1024 + 1)
                if not font_bytes:
                    raise ValueError("字体响应正文为空，未保存")
                if len(font_bytes) > 1024 * 1024:
                    raise ValueError("字体文件超过 1 MiB，未保存")
                font_path.write_bytes(font_bytes)
            if font_path.exists():
                font_hash = hashlib.sha256(font_path.read_bytes()).hexdigest()
        except Exception as exc:
            font_error = str(exc)
            font_error_path.write_text(font_error, encoding="utf-8")

    snapshot = folder / f"unresolved-{book['bookId']}.json"
    snapshot.write_text(json.dumps({
        "captured_at": datetime.now().astimezone().isoformat(),
        "board": board_key,
        "category": category,
        "rank_url": rank_url,
        "book_id": book["bookId"],
        "rank_record": book.get("rank_record", {}),
        "rank_title": book.get("rank_title", ""),
        "title_private_codes": sorted({f"{ord(char):04x}" for char in book.get("rank_title", "")
                                       if 0xE000 <= ord(char) <= 0xF8FF}),
        "detail_error": detail.get("error", ""),
        "decode_error": decode_error,
        "font_url": font_url,
        "font_sha256": font_hash,
        "font_capture_error": font_error,
        "rank_page_file": str(page_path.resolve()),
        "font_file": str(font_path.resolve()) if font_path.exists() else "",
        "fact_file": str(fact_file.resolve()),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot


def _enrich_headed_snapshots(session_dir: pathlib.Path, board_key: str, stderr_lines: list[str]) -> None:
    """为前台采集的待解析记录保存当时字体，支持新字体事后建表。"""
    cache: dict[str, bytes | str] = {}
    for snapshot_path in (session_dir / "unresolved" / board_key).rglob("unresolved-*.json"):
        try:
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
            font_url = str(snapshot.get("font_url") or "")
            if not font_url.startswith("https://") or not font_url.endswith(".otf"):
                continue
            if font_url not in cache:
                try:
                    request = Request(font_url, headers={"User-Agent": USER_AGENT})
                    with urlopen(request, timeout=25) as response:
                        data = response.read(1024 * 1024 + 1)
                    if not data or len(data) > 1024 * 1024:
                        raise ValueError("字体响应为空或超过 1 MiB")
                    cache[font_url] = data
                except Exception as exc:
                    cache[font_url] = str(exc)
            data = cache[font_url]
            if isinstance(data, str):
                snapshot["font_capture_error"] = data
            else:
                font_path = snapshot_path.parent / "rank-font.otf"
                font_path.write_bytes(data)
                actual_hash = hashlib.sha256(data).hexdigest()
                snapshot["font_verified"] = bool(snapshot.get("font_verified")) and (
                    snapshot.get("font_sha256") == actual_hash
                )
                snapshot["font_sha256"] = actual_hash
                snapshot["font_file"] = str(font_path.resolve())
            snapshot_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            stderr_lines.append(f"[fanqie] 前台诊断快照补全失败 {snapshot_path}: {exc}")


def _fetch_text(url: str, timeout: int = 25) -> str:
    request = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
        },
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(4 * 1024 * 1024)
            if not raw:
                raise RuntimeError(
                    f"响应正文为空 (HTTP {response.status}, Content-Type: "
                    f"{response.headers.get('Content-Type', '未知')}): {url}"
                )
    except HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}: {url}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"请求失败 {url}: {getattr(exc, 'reason', exc)}") from exc
    return raw.decode("utf-8", errors="replace")


def _extract_initial_state(page: str) -> dict:
    marker = "window.__INITIAL_STATE__="
    start = page.find(marker)
    if start < 0:
        raise ValueError("页面缺少 window.__INITIAL_STATE__")
    start += len(marker)
    script_end = page.find("</script>", start)
    if script_end < 0:
        script_end = len(page)
    end = page.rfind("};", start, script_end)
    if end < 0:
        raise ValueError("__INITIAL_STATE__ 结束位置无法识别")
    raw = page[start : end + 1]
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("__INITIAL_STATE__ 格式无效")
    return value


def _json_string_field(page: str, key: str) -> str:
    match = re.search(rf'"{re.escape(key)}"\s*:\s*"((?:\\.|[^"\\])*)"', page)
    if not match:
        return ""
    try:
        return json.loads(f'"{match.group(1)}"')
    except json.JSONDecodeError:
        return html_lib.unescape(match.group(1))


def _category_from_detail(page: str) -> str:
    raw = _json_string_field(page, "categoryV2")
    if raw:
        try:
            values = json.loads(raw)
            if isinstance(values, list) and values and isinstance(values[0], dict):
                name = str(values[0].get("Name", "")).strip()
                if name:
                    return name
        except json.JSONDecodeError:
            pass
    return _json_string_field(page, "category")


def _tags_from_abstract(abstract: str) -> str:
    match = re.search(r"[【\[]([^】\]]{2,80})[】\]]", abstract or "")
    if not match:
        return ""
    tags = [x.strip() for x in re.split(r"[+、,/\s]+", match.group(1)) if x.strip()]
    return "、".join(tags[:6])


def _clean_desc(value: str) -> str:
    text = re.sub(r"\s+", " ", value or "").strip()
    if len(text) <= 120:
        return text
    cut = text[:120]
    end = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"))
    return (cut[: end + 1] if end >= 30 else cut) + "..."


def _fetch_detail(book_id: str) -> dict:
    page = _fetch_text(f"https://fanqienovel.com/page/{book_id}")
    title = _json_string_field(page, "bookName")
    if not title:
        raise ValueError(f"详情页缺少 bookName: bookId={book_id}")
    abstract = _json_string_field(page, "abstract")
    return {
        "title": title,
        "author": _json_string_field(page, "author"),
        "desc": abstract,
        "category": _category_from_detail(page),
        "tags": _tags_from_abstract(abstract),
    }


def _fmt_count(value) -> str:
    try:
        number = int(str(value or "0"))
    except ValueError:
        return "未知"
    if number <= 0:
        return "未知"
    if number >= 10000:
        return f"{number / 10000:.1f}万"
    return str(number)


def _fmt_status(value) -> str:
    text = str(value)
    if text == "1":
        return "连载中"
    if text in {"0", "2"}:
        return "已完结"
    return text or "未知"


def _collector_args(profile) -> tuple[list[str], list[str], int]:
    args = list(profile.collector_args)
    channel = args[args.index("--channel") + 1] if "--channel" in args else "all"
    rank_type = args[args.index("--type") + 1] if "--type" in args else "all"
    top = int(args[args.index("--top") + 1]) if "--top" in args else 15
    channels = ["1", "0"] if channel == "all" else [channel]
    types = ["2", "1"] if rank_type == "all" else [rank_type]
    return channels, types, top


def _rank_categories(state: dict, channel: str) -> list[dict]:
    rank = state.get("rank") if isinstance(state.get("rank"), dict) else {}
    groups = rank.get("rankCategoryTypeList") if isinstance(rank.get("rankCategoryTypeList"), dict) else {}
    key = "male" if channel == "1" else "female"
    rows = groups.get(key) if isinstance(groups.get(key), list) else []
    out = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id", "")).strip()
        name = str(item.get("name", "")).strip()
        if cid and name:
            out.append({"id": cid, "name": name})
    return out


def _rank_books(state: dict, top: int) -> list[dict]:
    rank = state.get("rank") if isinstance(state.get("rank"), dict) else {}
    rows = rank.get("book_list") if isinstance(rank.get("book_list"), list) else []
    out = []
    for item in rows[:top]:
        if not isinstance(item, dict):
            continue
        book_id = str(item.get("bookId") or item.get("book_id") or "").strip()
        if not book_id:
            continue
        out.append(
            {
                "bookId": book_id,
                "rank_title": item.get("bookName") or "",
                "rank_author": item.get("author") or "",
                "rank_abstract": item.get("abstract") or "",
                "rank_record": item,
                "read_count": item.get("read_count") or item.get("readCount") or "",
                "wordNumber": item.get("wordNumber") or item.get("word_number") or "",
                "creationStatus": item.get("creationStatus"),
                "lastChapterTitle": item.get("lastChapterTitle") or "",
                "rankPosDiff": item.get("rankPosDiff"),
                "currentPos": item.get("currentPos"),
            }
        )
    return out


def _native_collect(profile, raw_dir: pathlib.Path, stdout_lines: list[str], stderr_lines: list[str], on_event=None,
                    on_progress=None,
                    *, rank_workers=None, detail_workers=None, cancel_event=None,
                    fast_http=False) -> list[str]:
    """番茄榜单 HTTP 直读。

    fast_http=True 时不逐本请求详情页：榜单页本身已带书名/作者/简介的 PUA 文本，
    用字体对照表解码即可（标题来源会标注）。详情页只作为可选的补全来源。
    """
    check_cancelled(cancel_event)
    channels, types, top = _collector_args(profile)
    tasks = [(channel, rank_type) for channel in channels for rank_type in types]
    if rank_workers is None:
        rank_workers = max(1, min(int(os.environ.get("MARKET_RANK_WORKERS", "2")), 4))
    if detail_workers is None:
        detail_workers = max(1, min(int(os.environ.get("MARKET_DETAIL_WORKERS", "6")), 12))
    if rank_workers > 1 and len(tasks) > 1:
        concurrency = min(rank_workers, len(tasks))
        event_lock = threading.Lock()
        results = [None] * len(tasks)

        def emit(*args, **kwargs):
            if on_event:
                with event_lock:
                    on_event(*args, **kwargs)

        def progress(*args, **kwargs):
            if on_progress:
                with event_lock:
                    on_progress(*args, **kwargs)

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = {}
            for index, (channel, rank_type) in enumerate(tasks):
                single = SimpleNamespace(collector_args=("--channel", channel, "--type", rank_type, "--top", str(top)))
                out, err = [], []
                future = pool.submit(
                    _native_collect, single, raw_dir, out, err, emit, progress,
                    rank_workers=1,
                    detail_workers=max(1, detail_workers // concurrency + (index < detail_workers % concurrency)),
                    cancel_event=cancel_event,
                    fast_http=fast_http,
                )
                futures[future] = (index, out, err)
            completed = 0
            for future in as_completed(futures):
                index, out, err = futures[future]
                try:
                    files = future.result()
                except JobCancelled:
                    raise
                except Exception as exc:
                    files = []
                    err.append(f"[fanqie] 并行榜单采集失败: {exc}")
                results[index] = (files, out, err)
                completed += 1
                emit(f"已完成 {completed}/{len(tasks)} 组榜单；继续采集其余榜单")
        fact_files = []
        for files, out, err in results:
            fact_files.extend(files)
            stdout_lines.extend(out)
            stderr_lines.extend(err)
        return fact_files

    fact_files: list[str] = []
    detail_cache: dict[str, dict] = {}
    workers = detail_workers

    for channel in channels:
        gender = "男频" if channel == "1" else "女频"
        seed_cat = "1141" if channel == "1" else "1139"
        for rank_type in types:
            check_cancelled(cancel_event)
            type_name = "阅读榜" if rank_type == "2" else "新书榜"
            board_key = f"{'male' if channel == '1' else 'female'}-{'read' if rank_type == '2' else 'new'}"
            if on_progress:
                on_progress(board_key, {"status": "running", "categories_done": 0, "categories_total": 0,
                                        "books": 0, "titles": 0, "current_category": "读取题材目录",
                                        "started_at": datetime.now().astimezone().isoformat()})
            stdout_lines.append(f"→ 采集 {gender}{type_name}（HTTP 直连，无 agent-browser 依赖）")
            if on_event:
                on_event(f"采集{gender}{type_name}：读取题材目录")
            try:
                seed_url = f"https://fanqienovel.com/rank/{channel}_{rank_type}_{seed_cat}"
                seed_page = _fetch_text(seed_url)
                seed_state = _extract_initial_state(seed_page)
                font_url = _rank_font_url(seed_page)
                font_map = None
                categories = _rank_categories(seed_state, channel)
                if not categories:
                    categories = [{"id": seed_cat, "name": "入口题材"}]
                if on_progress:
                    on_progress(board_key, {"categories_total": len(categories)})

                lines = [
                    f"# 番茄 · {gender}{type_name} · 全 {len(categories)} 题材",
                    "",
                    f"- 频道参数：channel={channel}，type={rank_type}",
                    f"- 抓取时间：{datetime.now().astimezone().isoformat()}",
                    f"- 每题材上限：{top}",
                    "- 采集方式：" + (
                        "番茄官网 SSR HTML 榜单页直读 + 字体对照表解码（快读，跳过逐本详情）"
                        if fast_http else "番茄官网 SSR HTML + 作品详情页 HTTP 直连"
                    ),
                    "",
                    "---",
                    "",
                ]
                total_books = 0
                resolved_titles = 0
                unresolved_titles = 0
                category_errors = 0
                detail_errors = 0
                stamp = datetime.now().astimezone().strftime("%Y%m%d")
                fact_path = raw_dir / f"番茄{gender}{type_name}_全题材_{stamp}.md"

                for index, category in enumerate(categories, start=1):
                    check_cancelled(cancel_event)
                    stdout_lines.append(f"  [{index}/{len(categories)}] {category['name']}")
                    if on_event:
                        on_event(f"采集{gender}{type_name} {index}/{len(categories)}：{category['name']}")
                    if on_progress:
                        on_progress(board_key, {"current_category": category["name"]})
                    try:
                        url = f"https://fanqienovel.com/rank/{channel}_{rank_type}_{category['id']}"
                        page = _fetch_text(url)
                        state = _extract_initial_state(page)
                        category_font_matches = bool(font_url) and _rank_font_url(page) == font_url
                        if font_map and not category_font_matches:
                            stderr_lines.append(
                                f"[fanqie] {gender}{type_name}/{category['name']} 榜单字体发生变化，标题对照表未启用"
                            )
                        books = _rank_books(state, top)
                        font_decode_error = "" if category_font_matches else "榜单字体与入口字体地址不一致"
                        lines.extend([f"## {category['name']} — {len(books)} 本", ""])
                        missing_ids = [b["bookId"] for b in books if b["bookId"] not in detail_cache]
                        if missing_ids and fast_http:
                            for book_id in missing_ids:
                                detail_cache[book_id] = {}
                        elif missing_ids:
                            with ThreadPoolExecutor(max_workers=workers) as pool:
                                futures = {pool.submit(_fetch_detail, book_id): book_id for book_id in missing_ids}
                                for future in as_completed(futures):
                                    check_cancelled(cancel_event)
                                    book_id = futures[future]
                                    try:
                                        detail_cache[book_id] = future.result()
                                    except Exception as exc:
                                        detail_errors += 1
                                        stderr_lines.append(
                                            f"[fanqie] {gender}{type_name}/{category['name']} "
                                            f"详情采集失败 bookId={book_id}: {exc}"
                                        )
                                        detail_cache[book_id] = {
                                            "title": "",
                                            "author": "",
                                            "desc": "",
                                            "category": "",
                                            "tags": "",
                                            "error": str(exc),
                                        }

                        for pos, book in enumerate(books, start=1):
                            detail = detail_cache.get(book["bookId"], {})
                            total_books += 1
                            title = str(detail.get("title") or "").strip()
                            author = str(detail.get("author") or "").strip()
                            abstract = str(detail.get("desc") or "").strip()
                            needs_rank_text = any((
                                not title and book.get("rank_title"),
                                not author and book.get("rank_author"),
                                not abstract and book.get("rank_abstract"),
                            ))
                            if needs_rank_text:
                                if category_font_matches and font_map is None:
                                    try:
                                        font_map = _load_rank_font_map(page)
                                    except Exception as exc:
                                        font_map = {}
                                        font_decode_error = str(exc)
                                        stderr_lines.append(
                                            f"[fanqie] {gender}{type_name} 榜单字体对照表不可用: {exc}"
                                        )
                                active_map = font_map if category_font_matches else {}
                                if not title:
                                    title = _decode_rank_title(book.get("rank_title", ""), active_map)
                                if not author:
                                    author = _decode_rank_title(book.get("rank_author", ""), active_map)
                                if not abstract:
                                    abstract = _decode_rank_title(book.get("rank_abstract", ""), active_map)
                            if not title:
                                unresolved_titles += 1
                                missing_codes = sorted({f"{ord(char):04x}" for char in book.get("rank_title", "")
                                                        if 0xE000 <= ord(char) <= 0xF8FF
                                                        and char not in (font_map or {})})
                                reason = font_decode_error or (
                                    f"未映射码点：{','.join(missing_codes)}" if missing_codes else "榜单标题为空"
                                )
                                try:
                                    snapshot = _write_unresolved_snapshot(
                                        raw_dir, board_key, category, url, page, book, detail, reason, fact_path
                                    )
                                    stderr_lines.append(
                                        f"[fanqie] {gender}{type_name}/{category['name']} "
                                        f"榜单标题未解析 bookId={book['bookId']}；诊断快照={snapshot}；原因={reason}"
                                    )
                                except Exception as exc:
                                    snapshot = None
                                    stderr_lines.append(
                                        f"[fanqie] {gender}{type_name}/{category['name']} "
                                        f"榜单标题未解析 bookId={book['bookId']}；快照保存失败={exc}；原因={reason}"
                                    )
                            if title:
                                resolved_titles += 1
                            author = author or "未知"
                            category_name = str(detail.get("category") or category["name"]).strip()
                            lines.append(f"### #{pos} {title or '（标题待解析）'}")
                            if title and not detail.get("title"):
                                lines.append("**标题来源：** 榜单字体对照表（详情页不可用）")
                            if not title and snapshot:
                                lines.append(f"**标题诊断快照：** {snapshot}")
                            lines.append(
                                f"*{author} · {category_name} · {_fmt_status(book['creationStatus'])} · "
                                f"{_fmt_count(book['read_count'])} 在读 · {_fmt_count(book['wordNumber'])}字*"
                            )
                            tags = detail.get("tags") or _tags_from_abstract(abstract)
                            if tags:
                                lines.append(f"**标签：** {tags}")
                            if book.get("rankPosDiff") not in (None, ""):
                                lines.append(f"**名次变化：** {book['rankPosDiff']}")
                            lines.append(f"**最新更新：** {book.get('lastChapterTitle') or '未知'}")
                            lines.append(f"**bookId：** {book['bookId']}")
                            lines.append(f"[作品页](https://fanqienovel.com/page/{book['bookId']})")
                            desc = _clean_desc(abstract)
                            if desc:
                                lines.extend(["", "**简介**", "", desc])
                            if detail.get("error"):
                                lines.append(f"**详情采集异常：** {detail['error']}")
                            lines.append("")
                        lines.extend(["---", ""])
                    except Exception as exc:
                        if isinstance(exc, JobCancelled):
                            raise
                        category_errors += 1
                        stderr_lines.append(f"[fanqie] {gender}{type_name}/{category['name']} 采集失败: {exc}")
                        lines.extend([f"## {category['name']} — 采集失败", "", f"- 错误：{exc}", "", "---", ""])
                    if on_progress:
                        on_progress(board_key, {"categories_done": index, "books": total_books,
                                                "titles": resolved_titles,
                                                "errors": category_errors + detail_errors})

                ratio = (resolved_titles / total_books) if total_books else 0
                quality = "[OK]" if ratio >= 0.5 else ("[无数据]" if total_books == 0 else "[标题解析异常]")
                lines[6:6] = [
                    f"- 标题解析：成功 {resolved_titles} / 共 {total_books}",
                    f"- 标题待处理快照：{unresolved_titles}",
                    f"- 数据质量：{quality}",
                    f"- 详情请求失败：{detail_errors}",
                    f"- 快读模式：{'榜单页直读 + 字体表解码（未逐本请求详情页）' if fast_http else '关闭'}",
                ]
                if total_books < 1:
                    raise RuntimeError("未采集到任何作品")
                path = fact_path
                path.write_text("\n".join(lines), encoding="utf-8")
                fact_files.append(str(path.resolve()))
                stdout_lines.append(f"  ✓ 已保存: {path}")
                if on_progress:
                    on_progress(board_key, {"status": "done", "current_category": "采集完成",
                                            "books": total_books, "titles": resolved_titles,
                                            "finished_at": datetime.now().astimezone().isoformat()})
                if on_event:
                    on_event(f"{gender}{type_name}采集完成：{total_books} 本，标题解析 {resolved_titles} 本")
            except Exception as exc:
                if isinstance(exc, JobCancelled):
                    raise
                stderr_lines.append(f"[fanqie] {gender}{type_name} 采集失败，跳过: {exc}")
                if on_progress:
                    on_progress(board_key, {"status": "failed", "current_category": "采集失败",
                                            "error": str(exc)[:250],
                                            "finished_at": datetime.now().astimezone().isoformat()})
                if on_event:
                    on_event(f"{gender}{type_name}采集失败：{str(exc)[:180]}", source="collector")

    return fact_files


def _chrome_executable() -> str:
    candidates = [
        os.environ.get("MARKET_CHROME_BIN"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
    ]
    for candidate in candidates:
        if candidate and pathlib.Path(candidate).is_file():
            return str(candidate)
    raise RuntimeError("未找到 Chrome；可设置 MARKET_CHROME_BIN 指向 chrome.exe")


def _kill_chrome_by_profile(profile_dir: str) -> int:
    """按 --user-data-dir 结束残留的调试 Chrome（启动器退出后真正的进程仍在跑）。"""

    if sys.platform != "win32":
        return 0
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{profile_dir}*' }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $_.ProcessId }"
    )
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=20)
        return len([line for line in (result.stdout or "").splitlines() if line.strip()])
    except Exception:
        return 0


class _ChromeHandle:
    """前台调试 Chrome 的句柄。

    启动器进程（我们 Popen 的那个）可能把浏览器交给新进程后自己先退出，
    因此不能拿它的退出当启动失败；清理时也要按 profile 兜底，避免残留窗口。
    """

    def __init__(self, proc: subprocess.Popen, profile_dir: pathlib.Path):
        self._proc = proc
        self._profile_dir = str(profile_dir)
        self.pid = proc.pid

    def poll(self):
        return self._proc.poll()

    def wait(self, timeout=None):
        return self._proc.wait(timeout=timeout)

    def terminate(self):
        if self._proc.poll() is None:
            self._proc.terminate()
        else:
            _kill_chrome_by_profile(self._profile_dir)

    kill = terminate


def _start_visible_chrome(port: int) -> _ChromeHandle:
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError(f"Chrome 调试端口 {port} 已被占用；请设置 MARKET_HEAD_CHROME_PORT")
    profile_dir = pathlib.Path(__file__).resolve().parents[2] / ".local-tools" / "chrome-profiles" / str(port)
    profile_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [_chrome_executable(), f"--remote-debugging-port={port}",
         f"--user-data-dir={profile_dir}", "--no-first-run", "--no-default-browser-check",
         "--new-window", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    handle = _ChromeHandle(proc, profile_dir)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as response:
                if response.status == 200:
                    return handle
        except (URLError, TimeoutError, OSError):
            pass
        time.sleep(0.25)
    handle.terminate()
    raise RuntimeError(f"前台 Chrome 未能在端口 {port} 启动")


def _headed_collect(profile, raw_dir, stdout_lines, stderr_lines, on_event=None, on_progress=None,
                    *, rank_workers=None, cancel_event=None):
    check_cancelled(cancel_event)
    channels, types, top = _collector_args(profile)
    tasks = [(channel, rank_type) for channel in channels for rank_type in types]
    workers = rank_workers if rank_workers is not None else int(os.environ.get("MARKET_RANK_WORKERS", "2"))
    concurrency = min(max(1, min(workers, 4)), len(tasks))
    base_port = int(os.environ.get("MARKET_HEAD_CHROME_PORT", "9322"))
    _chrome_executable()
    for port in range(base_port, base_port + concurrency):
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError(f"Chrome 调试端口 {port} 已被占用；请设置 MARKET_HEAD_CHROME_PORT")
    browser_bin = pathlib.Path(__file__).resolve().parents[2] / ".local-tools" / "agent-browser" / "node_modules" / ".bin"
    if not (browser_bin / "agent-browser.cmd").exists() and not shutil.which("agent-browser"):
        raise RuntimeError("缺少 agent-browser；请检查项目 .local-tools/agent-browser 安装")
    environment = dict(os.environ)
    environment["PATH"] = str(browser_bin) + os.pathsep + environment.get("PATH", "")
    event_lock = threading.Lock()
    session_dir = raw_dir / f"headed-{datetime.now().astimezone().strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    session_dir.mkdir(parents=True, exist_ok=True)

    def report_event(message):
        if on_event:
            with event_lock:
                on_event(message, source="collector")

    def report_progress(board, values):
        if on_progress:
            with event_lock:
                on_progress(board, values)

    def run_lane(lane_index, lane_tasks):
        check_cancelled(cancel_event)
        port = base_port + lane_index
        browser = _start_visible_chrome(port)
        results = []
        try:
            for channel, rank_type in lane_tasks:
                check_cancelled(cancel_event)
                gender = "男频" if channel == "1" else "女频"
                type_name = "阅读榜" if rank_type == "2" else "新书榜"
                board = f"{'male' if channel == '1' else 'female'}-{'read' if rank_type == '2' else 'new'}"
                command = [os.environ.get("NODE_BIN", "node"), str(profile.collector_script),
                           "--channel", channel, "--type", rank_type, "--top", str(top),
                           "--outdir", str(session_dir), "--port", str(port)]
                board_environment = dict(environment)
                report_event(f"前台 Chrome {port} 已启动，采集{gender}{type_name}")
                report_progress(board, {"status": "running", "started_at": datetime.now().astimezone().isoformat()})
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           text=True, encoding="utf-8", errors="replace", env=board_environment)
                errors = []

                def read_errors():
                    for line in process.stderr or []:
                        errors.append(line.rstrip())

                error_thread = threading.Thread(target=read_errors, daemon=True)
                error_thread.start()
                stop_cancel_watch = threading.Event()

                def watch_cancellation():
                    while not stop_cancel_watch.wait(0.2):
                        if cancel_event is not None and cancel_event.is_set():
                            terminate_process_tree(process)
                            return

                cancel_thread = threading.Thread(target=watch_cancellation, daemon=True)
                cancel_thread.start()
                timeout = int(os.environ.get("MARKET_COLLECTOR_TIMEOUT", "1800"))
                timed_out = threading.Event()

                def expire():
                    timed_out.set()
                    terminate_process_tree(process)

                timer = threading.Timer(timeout, expire)
                timer.start()
                try:
                    for line in process.stdout or []:
                        line = line.rstrip()
                        if line.startswith("@@RADAR_PROGRESS@@"):
                            try:
                                data = json.loads(line[len("@@RADAR_PROGRESS@@"):])
                                key = data.pop("board")
                                if data.get("status") in {"done", "failed"}:
                                    data["finished_at"] = datetime.now().astimezone().isoformat()
                                report_progress(key, data)
                            except (ValueError, KeyError):
                                stderr_lines.append(f"进度事件解析失败: {line[:240]}")
                        else:
                            stdout_lines.append(line)
                            if line.strip().startswith("[") or "已保存" in line:
                                report_event(f"{gender}{type_name}：{line.strip()[:160]}")
                            progress_match = re.match(r"^\s*\[\s*(\d+)\s*/\s*(\d+)\s*\]\s*(.+?)\s*$", line)
                            if progress_match:
                                report_progress(board, {
                                    "status": "running",
                                    "categories_done": int(progress_match.group(1)),
                                    "categories_total": int(progress_match.group(2)),
                                    "current_category": progress_match.group(3),
                                })
                    return_code = process.wait()
                finally:
                    timer.cancel()
                    stop_cancel_watch.set()
                    cancel_thread.join(timeout=1)
                    error_thread.join(timeout=2)
                if cancel_event is None or not cancel_event.is_set():
                    _enrich_headed_snapshots(session_dir, board, stderr_lines)
                check_cancelled(cancel_event)
                stderr_lines.extend(errors)
                files = list(session_dir.glob(f"番茄{gender}{type_name}_全题材_*.md"))
                if return_code == 0 and files:
                    results.extend(str(path.resolve()) for path in files)
                    report_progress(board, {"status": "done",
                                            "finished_at": datetime.now().astimezone().isoformat()})
                else:
                    reason = "采集超时" if timed_out.is_set() else (errors[-1] if errors else f"退出码 {return_code}")
                    report_progress(board, {"status": "failed", "current_category": "采集失败",
                                            "error": reason[:250], "finished_at": datetime.now().astimezone().isoformat()})
                    report_event(f"{gender}{type_name}采集失败：{reason[:160]}")
        finally:
            browser.terminate()
            try:
                browser.wait(timeout=5)
            except subprocess.TimeoutExpired:
                browser.kill()
        return results

    lanes = [tasks[index::concurrency] for index in range(concurrency)]
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(run_lane, index, lane) for index, lane in enumerate(lanes)]
        results = []
        for future in as_completed(futures):
            check_cancelled(cancel_event)
            results.extend(future.result())
    return results


def _backfill_titles(raw_dir, stderr_lines, on_event, cancel_event) -> None:
    """用随 skill 携带的字体对照表回填详情页缺失的书名。

    只改采集产出物；对照表或榜单回读不可用时只记日志，不让整个任务失败。
    """

    try:
        from market.collectors.fanqie_backfill import backfill_missing_titles
        report = backfill_missing_titles(raw_dir, apply=True, cancel_event=cancel_event)
    except Exception as exc:
        stderr_lines.append(f"[fanqie] 书名回填失败: {exc}")
        return
    filled = report.get("filled_total", 0)
    if filled:
        stderr_lines.append(f"[fanqie] 已用字体对照表回填书名 {filled} 条")
        if on_event:
            on_event(f"回填未解析书名 {filled} 条（字体对照表）")
    for message in report.get("errors") or []:
        stderr_lines.append(f"[fanqie] 回填：{message}")


def collect_fanqie_facts(profile, work_dir, log_dir, on_event=None, run_command=None, on_progress=None,
                         collector_mode="http", rank_workers=None, cancel_event=None,
                         fast_http=None):
    """采集番茄榜单与作品事实并写出机器可读清单。

    生产路径默认直接请求番茄官网 SSR HTML 与作品详情页，不再依赖全局
    agent-browser 或预先启动的 9222 Chrome。run_command 仅保留给单元测试和
    兼容旧采集脚本的显式调用。

    `fast_http`（HTTP 模式）：默认开启（可用 MARKET_HTTP_FAST=0 关闭）。只读
    榜单页并用字体对照表解码，跳过逐本详情请求；介绍/标签等字段取自榜单页。
    """
    if fast_http is None:
        fast_http = os.environ.get("MARKET_HTTP_FAST", "1").strip().lower() not in {"0", "false", "no"}

    work_dir = pathlib.Path(work_dir)
    raw_dir = work_dir / "raw"
    log_dir = pathlib.Path(log_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = raw_dir / "collection-manifest.json"
    stdout_path = log_dir / "collector.stdout.log"
    stderr_path = log_dir / "collector.stderr.log"
    required = os.environ.get("MARKET_COLLECTOR_REQUIRED", "1").strip().lower() not in {"0", "false", "no"}
    started_at = datetime.now().astimezone()
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    error = ""
    return_code = 0

    if on_event:
        on_event(f"采集事实：{profile.display_name}榜单与作品详情")

    command = [
        os.environ.get("NODE_BIN", "node"),
        str(profile.collector_script),
        *profile.collector_args,
        "--outdir",
        str(raw_dir),
        "--port",
        os.environ.get("MARKET_CDP_PORT", "9222"),
    ]

    try:
        check_cancelled(cancel_event)
        if run_command is not None:
            completed = run_command(
                command,
                cwd=str(work_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=int(os.environ.get("MARKET_COLLECTOR_TIMEOUT", "900")),
            )
            return_code = completed.returncode
            stdout_lines.append(completed.stdout or "")
            stderr_lines.append(completed.stderr or "")
            fact_files = sorted(str(path.resolve()) for path in raw_dir.glob("*.md"))
        elif collector_mode == "headed":
            fact_files = _headed_collect(profile, raw_dir, stdout_lines, stderr_lines, on_event, on_progress,
                                         rank_workers=rank_workers, cancel_event=cancel_event)
            return_code = 0 if fact_files else 1
            if fact_files:
                _backfill_titles(raw_dir, stderr_lines, on_event, cancel_event)
        else:
            fact_files = _native_collect(profile, raw_dir, stdout_lines, stderr_lines, on_event, on_progress,
                                         rank_workers=rank_workers, cancel_event=cancel_event,
                                         fast_http=fast_http)
            return_code = 0 if fact_files else 1
    except JobCancelled:
        error = "用户已终止任务"
        return_code = 2
        fact_files = []
    except Exception as exc:
        error = str(exc)
        stderr_lines.append(error)
        return_code = 1
        fact_files = []

    stdout = "\n".join(line for line in stdout_lines if line)
    stderr = "\n".join(line for line in stderr_lines if line)
    stdout_path.write_text(stdout, encoding="utf-8")
    stderr_path.write_text(stderr, encoding="utf-8")
    status = "cancelled" if return_code == 2 else ("ok" if return_code == 0 and fact_files else "failed")
    try:
        origin = profile.origin()
    except Exception as exc:  # skill 来源解析失败不应让采集作废
        origin = {"skill": getattr(profile, "skill_name", ""), "error": str(exc)}
        stderr_lines.append(f"[fanqie] skill 来源解析失败: {exc}")
        stderr_path.write_text("\n".join(line for line in stderr_lines if line), encoding="utf-8")
    manifest = {
        "schema_version": 3,
        "collector": "fanqie-cdp-headed" if collector_mode == "headed" else "fanqie-http-ssr",
        "skill_origin": origin,
        "upstream_version": origin.get("commit") or "unknown",
        "upstream_strategy_version": origin.get("skill") or getattr(profile, "skill_name", "unknown"),
        "profile": profile.key,
        "started_at": started_at.isoformat(),
        "finished_at": datetime.now().astimezone().isoformat(),
        "status": status,
        "required": required,
        "return_code": return_code,
        "command": command if run_command is not None else ["internal", "fanqie-cdp-headed" if collector_mode == "headed" else "fanqie-http-ssr"],
        "fact_files": fact_files,
        "diagnostic_files": sorted(str(path.resolve()) for path in (raw_dir / "unresolved").rglob("unresolved-*.json")),
        "stdout_log": str(stdout_path.resolve()),
        "stderr_log": str(stderr_path.resolve()),
        "error": error or (stderr.strip()[-1500:] if status != "ok" else ""),
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    if status == "cancelled":
        raise JobCancelled(error)

    if status == "ok":
        if on_event:
            on_event(f"事实采集完成：{len(fact_files)} 份榜单原始文件")
        return manifest

    message = "番茄事实采集失败；请查看采集日志与四组榜单状态"
    if required:
        raise RuntimeError(f"{message}。详情：{manifest['error'][-700:]}")
    if on_event:
        on_event(f"{message}；按显式降级配置继续分析", source="collector")
    return manifest
