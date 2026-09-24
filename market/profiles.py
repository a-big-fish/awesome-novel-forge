from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "plugins" / "novel-market-scan" / "skills" / "novel-market-scan"


@dataclass(frozen=True)
class MarketProfile:
    key: str
    market: str
    scope: str
    display_name: str
    report_prefix: str
    task_content: str
    sources: tuple[str, ...]
    skill_path: Path
    reference_paths: tuple[Path, ...]
    required_sections: tuple[str, ...]
    collector_script: Path
    collector_args: tuple[str, ...]


_COMMON_SOURCES = (
    "https://www.fanqiehub.com/",
    "https://www.fanqiehub.com/wordcloud",
    "https://wen1701.github.io/FanqieRankTracker/trend.html",
    "https://fanqienovel.com/rank/",
)


FANQIE_LONG = MarketProfile(
    key="fanqie-long",
    market="番茄小说",
    scope="long",
    display_name="番茄长篇",
    report_prefix="番茄长篇市场风向报告",
    task_content="采集番茄长篇阅读榜、新书榜、作品详情与趋势数据，生成月度市场风向报告",
    sources=_COMMON_SOURCES,
    skill_path=SKILL_ROOT / "SKILL.md",
    reference_paths=(
        SKILL_ROOT / "references" / "fanqie-long.md",
        SKILL_ROOT / "references" / "upstream" / "story-long-scan.SKILL.md",
        SKILL_ROOT / "references" / "upstream" / "scan-output-format.md",
        SKILL_ROOT / "references" / "upstream" / "genre-trends.md",
        SKILL_ROOT / "references" / "upstream" / "reader-profiling.md",
        SKILL_ROOT / "references" / "upstream" / "publishing-guide.md",
        SKILL_ROOT / "references" / "upstream" / "topic-decision.md",
    ),
    required_sections=("核心结论", "热门题材", "上升最快作品解析", "读者情绪", "选题建议", "风险提示"),
    collector_script=SKILL_ROOT / "scripts" / "fanqie-rank-scraper.js",
    collector_args=("--channel", "all", "--type", "all", "--top", "15"),
)


FANQIE_SHORT = MarketProfile(
    key="fanqie-short",
    market="番茄小说",
    scope="short",
    display_name="番茄短篇",
    report_prefix="番茄短篇市场风向报告",
    task_content="采集番茄榜单与作品详情，以短篇的情绪、开篇、反转和完读风险口径生成月度市场风向报告",
    sources=_COMMON_SOURCES,
    skill_path=SKILL_ROOT / "SKILL.md",
    reference_paths=(
        SKILL_ROOT / "references" / "fanqie-short.md",
        SKILL_ROOT / "references" / "upstream" / "story-short-scan.SKILL.md",
        SKILL_ROOT / "references" / "upstream" / "real-market-data.md",
        SKILL_ROOT / "references" / "upstream" / "topic-decision.md",
    ),
    required_sections=("核心结论", "情绪热度", "题材热点", "开篇与反转", "选题建议", "风险提示", "下次复扫"),
    collector_script=SKILL_ROOT / "scripts" / "fanqie-rank-scraper.js",
    collector_args=("--channel", "all", "--type", "all", "--top", "15"),
)


PROFILES = {profile.key: profile for profile in (FANQIE_LONG, FANQIE_SHORT)}


def get_profile(key: str | None = None) -> MarketProfile:
    selected = key or FANQIE_LONG.key
    try:
        return PROFILES[selected]
    except KeyError as exc:
        raise ValueError(f"暂不支持市场配置: {selected}") from exc


def profile_options():
    return [
        {"key": profile.key, "name": profile.display_name, "market": profile.market, "scope": profile.scope}
        for profile in PROFILES.values()
    ]
