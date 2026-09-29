from __future__ import annotations

import html as html_lib
import json
import os
import pathlib
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0 Safari/537.36"
)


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
    abstract = _json_string_field(page, "abstract")
    return {
        "title": _json_string_field(page, "bookName"),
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
                    *, rank_workers=None, detail_workers=None) -> list[str]:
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
                    rank_workers=1, detail_workers=max(1, detail_workers // concurrency),
                )
                futures[future] = (index, out, err)
            completed = 0
            for future in as_completed(futures):
                index, out, err = futures[future]
                try:
                    files = future.result()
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
                seed_state = _extract_initial_state(_fetch_text(seed_url))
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
                    "- 采集方式：番茄官网 SSR HTML + 作品详情页 HTTP 直连",
                    "",
                    "---",
                    "",
                ]
                total_books = 0
                resolved_titles = 0
                category_errors = 0

                for index, category in enumerate(categories, start=1):
                    stdout_lines.append(f"  [{index}/{len(categories)}] {category['name']}")
                    if on_event:
                        on_event(f"采集{gender}{type_name} {index}/{len(categories)}：{category['name']}")
                    if on_progress:
                        on_progress(board_key, {"current_category": category["name"]})
                    try:
                        url = f"https://fanqienovel.com/rank/{channel}_{rank_type}_{category['id']}"
                        state = _extract_initial_state(_fetch_text(url))
                        books = _rank_books(state, top)
                        lines.extend([f"## {category['name']} — {len(books)} 本", ""])
                        missing_ids = [b["bookId"] for b in books if b["bookId"] not in detail_cache]
                        if missing_ids:
                            with ThreadPoolExecutor(max_workers=workers) as pool:
                                futures = {pool.submit(_fetch_detail, book_id): book_id for book_id in missing_ids}
                                for future in as_completed(futures):
                                    book_id = futures[future]
                                    try:
                                        detail_cache[book_id] = future.result()
                                    except Exception as exc:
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
                            if title:
                                resolved_titles += 1
                            author = str(detail.get("author") or "未知").strip() or "未知"
                            category_name = str(detail.get("category") or category["name"]).strip()
                            lines.append(f"### #{pos} {title or '（标题待解析）'}")
                            lines.append(
                                f"*{author} · {category_name} · {_fmt_status(book['creationStatus'])} · "
                                f"{_fmt_count(book['read_count'])} 在读 · {_fmt_count(book['wordNumber'])}字*"
                            )
                            if detail.get("tags"):
                                lines.append(f"**标签：** {detail['tags']}")
                            if book.get("rankPosDiff") not in (None, ""):
                                lines.append(f"**名次变化：** {book['rankPosDiff']}")
                            lines.append(f"**最新更新：** {book.get('lastChapterTitle') or '未知'}")
                            lines.append(f"**bookId：** {book['bookId']}")
                            lines.append(f"[作品页](https://fanqienovel.com/page/{book['bookId']})")
                            desc = _clean_desc(str(detail.get("desc") or ""))
                            if desc:
                                lines.extend(["", "**简介**", "", desc])
                            if detail.get("error"):
                                lines.append(f"**详情采集异常：** {detail['error']}")
                            lines.append("")
                        lines.extend(["---", ""])
                    except Exception as exc:
                        category_errors += 1
                        stderr_lines.append(f"[fanqie] {gender}{type_name}/{category['name']} 采集失败: {exc}")
                        lines.extend([f"## {category['name']} — 采集失败", "", f"- 错误：{exc}", "", "---", ""])
                    if on_progress:
                        on_progress(board_key, {"categories_done": index, "books": total_books,
                                                "titles": resolved_titles, "errors": category_errors})

                ratio = (resolved_titles / total_books) if total_books else 0
                quality = "[OK]" if ratio >= 0.5 else ("[无数据]" if total_books == 0 else "[标题解析异常]")
                lines[6:6] = [
                    f"- 标题解析：成功 {resolved_titles} / 共 {total_books}",
                    f"- 数据质量：{quality}",
                ]
                if total_books < 1:
                    raise RuntimeError("未采集到任何作品")
                stamp = datetime.now().astimezone().strftime("%Y%m%d")
                path = raw_dir / f"番茄{gender}{type_name}_全题材_{stamp}.md"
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
                stderr_lines.append(f"[fanqie] {gender}{type_name} 采集失败，跳过: {exc}")
                if on_progress:
                    on_progress(board_key, {"status": "failed", "current_category": "采集失败",
                                            "error": str(exc)[:250],
                                            "finished_at": datetime.now().astimezone().isoformat()})
                if on_event:
                    on_event(f"{gender}{type_name}采集失败：{str(exc)[:180]}", source="collector")

    return fact_files


def collect_fanqie_facts(profile, work_dir, log_dir, on_event=None, run_command=None, on_progress=None):
    """采集番茄榜单与作品事实并写出机器可读清单。

    生产路径默认直接请求番茄官网 SSR HTML 与作品详情页，不再依赖全局
    agent-browser 或预先启动的 9222 Chrome。run_command 仅保留给单元测试和
    兼容旧采集脚本的显式调用。
    """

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
        else:
            fact_files = _native_collect(profile, raw_dir, stdout_lines, stderr_lines, on_event, on_progress)
            return_code = 0 if fact_files else 1
    except Exception as exc:
        error = str(exc)
        stderr_lines.append(error)
        return_code = 1
        fact_files = sorted(str(path.resolve()) for path in raw_dir.glob("*.md"))

    stdout = "\n".join(line for line in stdout_lines if line)
    stderr = "\n".join(line for line in stderr_lines if line)
    stdout_path.write_text(stdout, encoding="utf-8")
    stderr_path.write_text(stderr, encoding="utf-8")
    status = "ok" if return_code == 0 and fact_files else "failed"
    manifest = {
        "schema_version": 2,
        "collector": "fanqie-http-ssr",
        "upstream_version": "0.7.10",
        "upstream_strategy_version": "story-0.7.10",
        "profile": profile.key,
        "started_at": started_at.isoformat(),
        "finished_at": datetime.now().astimezone().isoformat(),
        "status": status,
        "required": required,
        "return_code": return_code,
        "command": command if run_command is not None else ["internal", "fanqie-http-ssr"],
        "fact_files": fact_files,
        "stdout_log": str(stdout_path.resolve()),
        "stderr_log": str(stderr_path.resolve()),
        "error": error or (stderr.strip()[-1500:] if status != "ok" else ""),
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    if status == "ok":
        if on_event:
            on_event(f"事实采集完成：{len(fact_files)} 份榜单原始文件")
        return manifest

    message = "番茄事实采集失败；当前采集器使用官网 HTTP 直连，不依赖 agent-browser"
    if required:
        raise RuntimeError(f"{message}。详情：{manifest['error'][-700:]}")
    if on_event:
        on_event(f"{message}；按显式降级配置继续分析", source="collector")
    return manifest
