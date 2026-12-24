# -*- coding: utf-8 -*-
"""市场风向的外部热点来源采集器。

设计前提：**模型不碰网络**。所有外部访问都在服务侧完成，落盘成原始响应 +
结构化摘要，报告 Agent 只读事实文件。

来源与口径来自 2026-10-11 那一次成功运行留下的可复现规格
（见 `E:/novels/风向报告/work/2026-10/market/scripts/`），包括：
- fanqiehub 的公开 JSON 接口（categories / trending dashboard / trending rising /
  analysis title-words）；
- FanqieRankTracker 的静态数据文件（dates / api lastest / latest_ranks /
  market_summary / 每日 trends）。

已知的稳定缺口：`/api/trending/dark-horse|newcomers|promotions|adaptation-potential`
返回 403（会员专享），黑马只能取 dashboard 内嵌的 Top10。这类缺口记录成
`status=forbidden`，不作为失败。
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from market.cancellation import check_cancelled

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
HUB = "https://www.fanqiehub.com"
RANKTRACKER = "https://wen1701.github.io/FanqieRankTracker/"
TIMEOUT = 60
TREND_DAYS_ENV = "MARKET_HOT_TREND_DAYS"
DEFAULT_TREND_DAYS = 7
PROXY_ENV = "MARKET_HOT_PROXY"
INSECURE_ENV = "MARKET_HOT_INSECURE_TLS"


@dataclass(frozen=True)
class HotSource:
    source_id: str
    filename: str
    url: str
    kind: str = "json"          # json | html
    referer: str = ""
    family: str = ""            # fanqiehub | ranktracker
    note: str = ""


@dataclass
class SourceResult:
    source_id: str
    filename: str
    url: str
    family: str
    kind: str
    status: str = "pending"     # ok | forbidden | not_found | failed
    http_status: int | None = None
    bytes: int = 0
    sha256: str = ""
    data_date: str = ""
    item_count: int | None = None
    error: str = ""
    file: str = ""
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "source_id": self.source_id,
            "url": self.url,
            "family": self.family,
            "kind": self.kind,
            "status": self.status,
            "http_status": self.http_status,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "data_date": self.data_date,
            "item_count": self.item_count,
            "error": self.error,
            "file": self.file,
            "note": self.note,
        }


def build_sources(trend_days: int = DEFAULT_TREND_DAYS, today: date | None = None) -> list[HotSource]:
    """固定来源清单。顺序即采集顺序。"""

    today = today or datetime.now().astimezone().date()
    sources = [
        HotSource("fanqiehub.home", "fanqie_home", f"{HUB}/", "html", family="fanqiehub",
                  note="首页热点仪表盘"),
        HotSource("fanqiehub.wordcloud", "fanqie_wordcloud", f"{HUB}/wordcloud", "html",
                  family="fanqiehub", note="标题词云页"),
        HotSource("fanqiehub.categories", "hub_api_categories", f"{HUB}/api/categories",
                  referer=f"{HUB}/", family="fanqiehub"),
        HotSource("fanqiehub.dashboard.d1", "hub_api_dashboard_days1",
                  f"{HUB}/api/trending/dashboard?days=1", referer=f"{HUB}/", family="fanqiehub"),
        HotSource("fanqiehub.dashboard.d3", "hub_api_dashboard_days3",
                  f"{HUB}/api/trending/dashboard?days=3", referer=f"{HUB}/", family="fanqiehub"),
        HotSource("fanqiehub.dashboard.d7", "hub_api_dashboard_days7",
                  f"{HUB}/api/trending/dashboard?days=7", referer=f"{HUB}/", family="fanqiehub"),
        HotSource("fanqiehub.trending.rising", "hub_api_trending_rising",
                  f"{HUB}/api/trending/rising?days=7", referer=f"{HUB}/", family="fanqiehub"),
        HotSource("fanqiehub.title_words.all", "hub_api_title_words_all",
                  f"{HUB}/api/analysis/title-words", referer=f"{HUB}/wordcloud", family="fanqiehub",
                  note="未带筛选的名词云"),
        HotSource("ranktracker.dates", "rank_dates", f"{RANKTRACKER}data/dates.json",
                  family="ranktracker", note="可用日期索引"),
        HotSource("ranktracker.api_lastest", "rank_api_lastest", f"{RANKTRACKER}api/lastest.json",
                  family="ranktracker"),
        HotSource("ranktracker.market_summary", "rank_market_summary",
                  f"{RANKTRACKER}data/market_summary.json", family="ranktracker",
                  note="7/14/30 日档题材与主题汇总"),
        HotSource("ranktracker.latest_ranks", "rank_latest_ranks",
                  f"{RANKTRACKER}data/latest_ranks.json", family="ranktracker",
                  note="当期女频榜单与作品字段"),
    ]

    wordcloud_referer = f"{HUB}/wordcloud"
    for name, params in (
        ("nv", {"platform": "女频"}),
        ("nan", {"platform": "男频"}),
        ("nv_xinshu", {"platform": "女频", "board_type": "新书榜"}),
        ("nan_xinshu", {"platform": "男频", "board_type": "新书榜"}),
    ):
        query = urllib.parse.urlencode(params)
        sources.append(HotSource(
            f"fanqiehub.title_words.{name}", f"hub_api_title_words_{name}",
            f"{HUB}/api/analysis/title-words?{query}", referer=wordcloud_referer,
            family="fanqiehub",
        ))

    for offset in range(trend_days):
        day = today - timedelta(days=trend_days - 1 - offset)
        stamp = day.isoformat()
        sources.append(HotSource(
            f"ranktracker.trends.{stamp}", f"ranktracker_daily_{stamp}",
            f"{RANKTRACKER}data/trends/{stamp}.json", family="ranktracker",
            note="当日趋势快照",
        ))

    # 会员专享接口：预期 403，单独记录成缺口，不参与失败判定。
    for name in ("dark-horse", "newcomers", "promotions", "adaptation-potential"):
        sources.append(HotSource(
            f"fanqiehub.trending.{name}", f"hub_api_trending_{name.replace('-', '_')}",
            f"{HUB}/api/trending/{name}?days=7", referer=f"{HUB}/", family="fanqiehub",
            note="会员专享，预期 403",
        ))
    return sources


def _opener(proxy: str | None, verify_tls: bool):
    handlers = []
    if not verify_tls:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=context))
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def _request(url: str, referer: str, kind: str):
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept": "application/json" if kind == "json" else "text/html,application/xhtml+xml",
    }
    if referer:
        headers["Referer"] = referer
    return urllib.request.Request(url, headers=headers)


def _data_date(payload: object) -> str:
    if isinstance(payload, dict):
        for key in ("data_date", "date", "updated_at", "last_updated"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        data = payload.get("data")
        if isinstance(data, dict):
            found = _data_date(data)
            if found:
                return found
    return ""


def _item_count(payload: object) -> int | None:
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, dict):
        for key in ("data", "dates", "categories", "total"):
            value = payload.get(key)
            if isinstance(value, list):
                return len(value)
            if isinstance(value, int):
                return value
        periods = payload.get("periods")
        if isinstance(periods, dict):
            return len(periods)
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get("words"), list):
            return len(data["words"])
    return None


def load_collected(work_dir):
    """重新读入已采集的原始响应（不联网），用于重建摘要或离线复算。"""

    work_dir = pathlib.Path(work_dir)
    manifest_path = work_dir / "raw" / "hot-sources-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    payloads: dict[str, object] = {}
    for item in manifest.get("sources") or []:
        if item.get("status") != "ok" or item.get("kind") != "json":
            continue
        path = pathlib.Path(item.get("file") or "")
        if not path.exists():
            continue
        try:
            payloads[item["source_id"]] = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
    return manifest, payloads


def _payload_or_none(raw: bytes, kind: str):
    if kind != "json":
        return None
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return None


def collect_hot_sources(work_dir, *, on_event=None, cancel_event=None,
                        sources: list[HotSource] | None = None,
                        opener=None, sleep=time.sleep) -> dict:
    """采集外部热点来源并落盘，返回清单（含每个来源的状态与质量）。

    - 原始响应写到 `<work_dir>/raw/`，摘要由 build_digest 生成；
    - 单个来源失败只记状态，不中断；全部失败才抛错。
    - `opener` 仅用于测试注入。
    """

    work_dir = pathlib.Path(work_dir)
    raw_dir = work_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    sources = sources if sources is not None else build_sources(
        trend_days=max(1, int(os.environ.get(TREND_DAYS_ENV, DEFAULT_TREND_DAYS)))
    )
    proxy = (os.environ.get(PROXY_ENV) or os.environ.get("HTTPS_PROXY")
             or os.environ.get("https_proxy") or "").strip()
    verify_tls = os.environ.get(INSECURE_ENV, "").strip().lower() not in {"1", "true", "yes"}
    own_opener = opener or _opener(proxy or None, verify_tls)

    started_at = datetime.now().astimezone().isoformat()
    results: list[SourceResult] = []
    payloads: dict[str, object] = {}

    for source in sources:
        check_cancelled(cancel_event)
        result = SourceResult(source_id=source.source_id, filename=source.filename,
                              url=source.url, family=source.family, kind=source.kind,
                              note=source.note)
        if on_event:
            on_event(f"采集 {source.source_id}")
        try:
            request = _request(source.url, source.referer, source.kind)
            with own_opener.open(request, timeout=TIMEOUT) as response:
                raw = response.read()
                result.http_status = getattr(response, "status", None)
            result.bytes = len(raw)
            result.sha256 = hashlib.sha256(raw).hexdigest()
            payload = _payload_or_none(raw, source.kind)
            if source.kind == "json" and payload is None:
                raise ValueError("响应不是合法 JSON")
            if payload is None and len(raw) < 200:
                raise ValueError(f"响应正文过短（{len(raw)} 字节）")
            suffix = "json" if source.kind == "json" else "html"
            target = raw_dir / f"{source.filename}_{_stamp()}.{suffix}"
            target.write_bytes(raw)
            result.file = str(target)
            result.status = "ok"
            if payload is not None:
                payloads[source.source_id] = payload
                result.data_date = _data_date(payload)
                result.item_count = _item_count(payload)
        except urllib.error.HTTPError as exc:
            result.http_status = exc.code
            result.error = f"HTTP {exc.code}"
            result.status = {403: "forbidden", 404: "not_found"}.get(exc.code, "failed")
        except Exception as exc:  # 网络/TLS/解析失败都只记录
            result.error = f"{type(exc).__name__}: {exc}"
            result.status = "failed"
        results.append(result)
        if on_event:
            suffix = f"，数据日期 {result.data_date}" if result.data_date else ""
            on_event(f"{source.source_id} → {result.status}{suffix}")
        if source.family == "fanqiehub" and result.status == "ok":
            sleep(0.3)

    ok = [item for item in results if item.status == "ok"]
    if not ok:
        raise RuntimeError("所有热点来源均采集失败：" + "；".join(
            f"{item.source_id}={item.error or item.status}" for item in results
        ))

    manifest = {
        "schema_version": 1,
        "kind": "hot-sources",
        "collector": "market.collectors.hot_sources",
        "started_at": started_at,
        "finished_at": datetime.now().astimezone().isoformat(),
        "proxy_used": bool(proxy),
        "tls_verified": verify_tls,
        "status": "ok" if len(ok) == len(results) else "partial",
        "ok_count": len(ok),
        "total_count": len(results),
        "sources": [item.as_dict() for item in results],
        "fact_files": [item.file for item in ok],
        "gaps": [
            {"source_id": item.source_id, "status": item.status, "error": item.error}
            for item in results if item.status != "ok"
        ],
    }
    manifest_path = raw_dir / "hot-sources-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest["manifest_path"] = str(manifest_path)
    return {"manifest": manifest, "payloads": payloads, "results": results}


def _stamp() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def _top_words(payload, limit=25) -> list[tuple[str, float]]:
    data = (payload or {}).get("data") if isinstance(payload, dict) else None
    words = (data or {}).get("words") if isinstance(data, dict) else None
    out: list[tuple[str, float]] = []
    for item in words or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                out.append((str(item[0]), float(item[1])))
            except (TypeError, ValueError):
                continue
    out.sort(key=lambda pair: pair[1], reverse=True)
    return out[:limit]


def _render_trend(trend) -> str:
    """把榜单变化字段压成一行；trend 是结构化对象，不能整块塞进摘要。"""

    if not isinstance(trend, dict):
        return f"（趋势 {trend}）" if trend else ""
    parts: list[str] = []
    if trend.get("new_count"):
        parts.append(f"新上榜 {trend['new_count']}")
    if trend.get("dropped_count"):
        parts.append(f"掉榜 {trend['dropped_count']}")
    new_books = [str(item) for item in (trend.get("new_books") or [])][:3]
    if new_books:
        parts.append("新入：" + "、".join(new_books))
    risers = [f"{item.get('title')}({item.get('change')})"
              for item in (trend.get("top_risers") or []) if isinstance(item, dict)][:3]
    if risers:
        parts.append("升：" + "、".join(risers))
    fallers = [f"{item.get('title')}({item.get('change')})"
               for item in (trend.get("top_fallers") or []) if isinstance(item, dict)][:3]
    if fallers:
        parts.append("降：" + "、".join(fallers))
    return "；" + "；".join(parts) if parts else ""


def _words_meta(payload) -> dict:
    data = (payload or {}).get("data") if isinstance(payload, dict) else None
    data = data if isinstance(data, dict) else {}
    return {
        "data_date": str(data.get("data_date") or ""),
        "from_cache": bool(data.get("from_cache")),
        "total_books": data.get("total_books"),
        "total_words": data.get("total_words"),
    }


def build_digest(payloads: dict, manifest: dict) -> str:
    """把原始响应压成模型可直接读的结构化摘要（不新增任何事实）。"""

    lines: list[str] = ["# 市场风向外部来源事实摘要", ""]
    lines.append("- 生成时间：" + datetime.now().astimezone().isoformat())
    lines.append(f"- 采集状态：{manifest.get('status')}"
                 f"（成功 {manifest.get('ok_count')}/{manifest.get('total_count')}）")
    lines.append("")

    lines += ["## 一、采集概况", ""]
    lines.append("| 来源 | 状态 | HTTP | 数据日期 | 字节 | 条目 |")
    lines.append("|---|---|---|---|---|---|")
    for item in manifest.get("sources", []):
        lines.append("| {source_id} | {status} | {http} | {day} | {size} | {count} |".format(
            source_id=item["source_id"], status=item["status"],
            http=item.get("http_status") if item.get("http_status") is not None else "-",
            day=item.get("data_date") or "-", size=item.get("bytes") or 0,
            count=item.get("item_count") if item.get("item_count") is not None else "-",
        ))
    gaps = manifest.get("gaps") or []
    if gaps:
        lines += ["", "数据缺口（不得据此编造结论）："]
        for gap in gaps:
            lines.append(f"- {gap['source_id']}：{gap['status']}"
                         + (f"（{gap['error']}）" if gap.get("error") else ""))
    lines.append("")

    dashboard = payloads.get("fanqiehub.dashboard.d7") or payloads.get("fanqiehub.dashboard.d3")
    data = (dashboard or {}).get("data") if isinstance(dashboard, dict) else None
    data = data if isinstance(data, dict) else {}

    if data:
        lines += ["## 二、热点标签（fanqiehub，7 日窗口，按权重降序）", ""]
        lines.append(f"- 数据日期：{data.get('data_date') or '未知'}")
        for name, value in [(t.get("name"), t.get("value")) for t in (data.get("hot_tags") or [])][:30]:
            lines.append(f"- {name}：{value}")
        lines.append("")

        lines += ["## 三、题材趋势（7 日窗口）", ""]
        lines.append("| 题材 | 上升数 | 下降数 | 本数 | 平均在读 | 总在读 |")
        lines.append("|---|---|---|---|---|---|")
        trends = list(data.get("category_trends") or [])
        trends.sort(key=lambda row: (row.get("rising_count") or 0) - (row.get("falling_count") or 0),
                    reverse=True)
        for row in trends:
            lines.append("| {c} | {r} | {f} | {n} | {avg} | {total} |".format(
                c=row.get("category"), r=row.get("rising_count"), f=row.get("falling_count"),
                n=row.get("book_count"), avg=row.get("avg_readers"), total=row.get("total_readers")))
        lines.append("")

        if data.get("dark_horses"):
            lines += ["## 四、黑马 Top10（首页仪表盘内嵌，会员详情接口 403 不可用）", ""]
            for row in data["dark_horses"]:
                lines.append("- 《{title}》/ {author} / {cat} / 发布 {days} 天 / 当前在读 {reads} / "
                             "日均涨粉 {fans} / 排名 {rank}".format(
                                 title=row.get("书名"), author=row.get("作者"), cat=row.get("分类"),
                                 days=row.get("发布天数"), reads=row.get("当前在读"),
                                 fans=row.get("日均涨粉"), rank=row.get("排名")))
            lines.append("")

    rising = payloads.get("fanqiehub.trending.rising")
    rows = (rising or {}).get("data") if isinstance(rising, dict) else None
    if isinstance(rows, list) and rows:
        lines += [f"## 五、上升最快作品（{rows[0].get('days_range', 7)} 日，共 {len(rows)} 条）", ""]
        for row in rows:
            lines.append("- 《{title}》/ {author} / {cat} / 平台 {pf} / 上升 {up} 名 / 当前在读 {reads} / "
                         "字数 {words} 万".format(
                             title=row.get("书名"), author=row.get("作者"), cat=row.get("分类"),
                             pf=row.get("平台"), up=row.get("上升名次"),
                             reads=row.get("当前在读"), words=row.get("字数")))
        lines.append("")

    word_sources = [(key, value) for key, value in payloads.items()
                    if key.startswith("fanqiehub.title_words.")]
    if word_sources:
        lines += ["## 六、书名热词（fanqiehub 词云接口）", ""]
        for key, payload in sorted(word_sources):
            meta = _words_meta(payload)
            words = _top_words(payload)
            if not words:
                continue
            flag = "，来源标注 from_cache=true，权重可能未经阅读加权" if meta["from_cache"] else ""
            lines.append(f"### {key.split('.')[-1]}（数据日期 {meta['data_date'] or '未知'}，"
                         f"覆盖 {meta['total_books']} 本{flag}）")
            lines.append("- " + "、".join(f"{word}({int(weight)})" for word, weight in words))
            lines.append("")

    summary = payloads.get("ranktracker.market_summary")
    periods = (summary or {}).get("periods") if isinstance(summary, dict) else None
    if isinstance(periods, dict) and periods:
        lines += ["## 七、FanqieRankTracker 题材与主题汇总", ""]
        lines.append(f"- 数据日期：{(summary or {}).get('date') or '未知'}"
                     f"（上期 {(summary or {}).get('prev_date') or '未知'}）")
        for period in ("7", "14", "30"):
            block = periods.get(period)
            if not isinstance(block, dict):
                continue
            lines.append("")
            lines.append(f"### {period} 日档（source={block.get('source') or '未知'}）")
            if block.get("summary"):
                lines.append(f"- 摘要：{block['summary']}")
            for key, label in (("hot_genres", "热门品类"), ("hot_types", "热门类型"),
                               ("hot_themes", "热门主题")):
                items = block.get(key) or []
                if not items:
                    continue
                rendered = "、".join(
                    f"{i.get('name')}(score={i.get('score')}, 新{ i.get('new_count') }/降{i.get('dropped_count')})"
                    for i in items[:8]
                )
                lines.append(f"- {label}：{rendered}")
        lines.append("")

    ranks = payloads.get("ranktracker.latest_ranks")
    if isinstance(ranks, dict) and ranks.get("categories"):
        lines += ["## 八、FanqieRankTracker 当期女频榜单", ""]
        lines.append(f"- 数据日期：{ranks.get('date')}（上期 {ranks.get('prev_date')}）")
        for category in ranks["categories"]:
            books = category.get("books") or []
            if not books:
                continue
            lines.append(
                f"- {category.get('name')}（{len(books)} 本）："
                f"首位《{books[0].get('title')}》{books[0].get('author')} / {books[0].get('reads')}"
                f"{_render_trend(category.get('trend'))}"
            )
        lines.append("")

    dates = payloads.get("ranktracker.dates")
    if isinstance(dates, dict) and dates.get("dates"):
        available = dates["dates"]
        lines += ["## 九、趋势快照可用日期", "",
                  f"- 共 {len(available)} 天，最新 {available[-1]}，最早 {available[0]}", ""]

    return "\n".join(lines).rstrip() + "\n"


def write_digest(work_dir, payloads, manifest) -> pathlib.Path:
    digest_dir = pathlib.Path(work_dir) / "digests"
    digest_dir.mkdir(parents=True, exist_ok=True)
    path = digest_dir / "hot-sources.md"
    path.write_text(build_digest(payloads, manifest), encoding="utf-8")
    manifest["digest_file"] = str(path)
    manifest_path = pathlib.Path(manifest.get("manifest_path") or "")
    if manifest_path:
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
