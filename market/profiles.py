from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from market import skill_source

ROOT = Path(__file__).resolve().parents[1]
PROFILE_DIR = ROOT / "prompt" / "profiles"


@dataclass(frozen=True)
class MarketProfile:
    """一个「平台 + 口径」的分析配置。

    规范文件分两类，来源刻意分开，便于在清单里写清本次用的是哪一份：

    - `skill_name` + `skill_reference_relpaths`：读本机安装的 oh-story skill，
      每次访问时才解析路径，用户更新 skill 后立即生效（热更换）。
    - `project_reference_relpaths`：项目自有的口径补充，放在 `prompt/profiles/`。
    """

    key: str
    market: str
    scope: str
    display_name: str
    report_prefix: str
    task_content: str
    sources: tuple[str, ...]
    skill_name: str
    skill_reference_relpaths: tuple[tuple[str, ...], ...]
    project_reference_relpaths: tuple[str, ...]
    collector_relpath: tuple[str, ...]
    collector_args: tuple[str, ...]
    collector_skill_name: str = ""

    @property
    def skill_path(self) -> Path:
        """oh-story skill 的 SKILL.md（每次访问重新解析，支持热更换）。"""

        return skill_source.skill_file(self.skill_name, "SKILL.md")

    @property
    def skill_reference_paths(self) -> tuple[Path, ...]:
        return tuple(
            skill_source.skill_file(self.skill_name, *parts)
            for parts in self.skill_reference_relpaths
        )

    @property
    def project_reference_paths(self) -> tuple[Path, ...]:
        return tuple(PROFILE_DIR.joinpath(*parts.split("/")) for parts in self.project_reference_relpaths)

    @property
    def reference_paths(self) -> tuple[Path, ...]:
        """完整规范集合：项目口径在前，oh-story 平台规范在后。"""

        return self.project_reference_paths + self.skill_reference_paths

    @property
    def collector_script(self) -> Path:
        """采集脚本。短篇复用长篇的番茄采集器，因此允许单独指定来源 skill。"""

        return skill_source.skill_file(self.collector_skill_name or self.skill_name,
                                       *self.collector_relpath)

    def origin(self) -> dict:
        """本次解析到的 skill 来源，用于写进任务清单。"""

        return skill_source.describe_origin(self.skill_name).as_dict()


_COMMON_SOURCES = (
    "https://www.fanqiehub.com/",
    "https://www.fanqiehub.com/wordcloud",
    "https://wen1701.github.io/FanqieRankTracker/trend.html",
    "https://fanqienovel.com/rank/",
)

_SCRAPER = ("scripts", "fanqie-rank-scraper.js")


FANQIE_LONG = MarketProfile(
    key="fanqie-long",
    market="番茄小说",
    scope="long",
    display_name="番茄长篇",
    report_prefix="番茄长篇市场风向报告",
    task_content="采集番茄长篇阅读榜、新书榜、作品详情与趋势数据，生成月度市场风向报告",
    sources=_COMMON_SOURCES,
    skill_name="story-long-scan",
    skill_reference_relpaths=(
        ("references", "platform-fanqie.md"),
        ("references", "genre-trends.md"),
        ("references", "topic-decision.md"),
    ),
    project_reference_relpaths=("fanqie-long.md",),
    collector_relpath=_SCRAPER,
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
    skill_name="story-short-scan",
    skill_reference_relpaths=(
        ("references", "real-market-data.md"),
        ("references", "topic-match.md"),
        ("references", "manual-rank-input.md"),
    ),
    project_reference_relpaths=("fanqie-short.md",),
    collector_relpath=_SCRAPER,
    collector_args=("--channel", "all", "--type", "all", "--top", "15"),
    # oh-story 把「番茄短篇」当手动输入平台（story-short-scan 没有番茄采集器），
    # 项目仍然复用番茄榜单做短篇口径分析，因此显式借长篇的采集器。
    collector_skill_name="story-long-scan",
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
