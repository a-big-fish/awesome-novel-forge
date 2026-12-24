# -*- coding: utf-8 -*-
"""按本机安装的 oh-story skill 解析规范文件（热更换，不做 vendored 副本）。

设计目标：本项目自己持有 `skills/`：

- `skills/references/` 是本项目自己的参考文件（入库）；
- `skills/oh-story` 是指向本机 oh-story skills 目录的联接（不入库，用
  `scripts/link_oh_story.py` 建立/重建）。

因此上游 oh-story 更新或重装都不影响本项目自己的文件；重新指向新安装后，
采集脚本与规范整体热更换。本模块**只在调用时解析路径**，不缓存、不在 import 期求值。
"""

from __future__ import annotations

import os
import pathlib
import subprocess
from dataclasses import dataclass

SKILLS_ENV = "OH_STORY_SKILLS_DIR"
REQUIRED_SKILL = "story-long-scan"
PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
PROJECT_LINK = PROJECT_ROOT / "skills" / "oh-story"
PROJECT_SKILLS = PROJECT_ROOT / "skills"
HOST_SKILL_DIRS = (
    (".dsh", "skills"),
    (".codex", "skills"),
    (".claude", "skills"),
)


class SkillSourceError(RuntimeError):
    """找不到可用的 oh-story skill 安装。"""


def _candidate_roots() -> list[pathlib.Path]:
    roots: list[pathlib.Path] = []
    explicit = (os.environ.get(SKILLS_ENV) or "").strip()
    if explicit:
        roots.append(pathlib.Path(explicit))
    roots.append(PROJECT_LINK)      # 本项目 skills/oh-story（指向本机安装）
    roots.append(PROJECT_SKILLS)    # 若把单个 skill 直接联接在 skills/ 下
    home = pathlib.Path(os.environ.get("USERPROFILE") or pathlib.Path.home())
    for parts in HOST_SKILL_DIRS:
        roots.append(home.joinpath(*parts))
    return roots


def _is_skills_root(path: pathlib.Path) -> bool:
    return (path / REQUIRED_SKILL / "SKILL.md").is_file()


def skills_root() -> pathlib.Path:
    """返回本机 oh-story skills 根目录。找不到时给出可执行的提示。"""

    checked: list[str] = []
    for root in _candidate_roots():
        checked.append(str(root))
        if _is_skills_root(root):
            return root
    raise SkillSourceError(
        "未找到可用的 oh-story skill 安装；已检查：" + "；".join(checked)
        + f"。请安装 oh-story（或用 {SKILLS_ENV} 指定含 story-* 的目录）。"
    )


def skill_dir(name: str) -> pathlib.Path:
    """返回某个 skill 的目录；不存在时报错并说明查找位置。"""

    root = skills_root()
    path = root / name
    if not (path / "SKILL.md").is_file():
        raise SkillSourceError(f"{root} 下没有 skill {name}（缺少 SKILL.md）")
    return path


def skill_file(name: str, *parts: str) -> pathlib.Path:
    """解析 skill 内的文件路径；缺失时直接报错，避免静默读到空内容。"""

    path = skill_dir(name).joinpath(*parts)
    if not path.exists():
        raise SkillSourceError(f"skill {name} 缺少文件：{path}")
    return path


def _git_commit(path: pathlib.Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""


@dataclass(frozen=True)
class SkillOrigin:
    """本次实际使用的规范来源，用于写进任务清单与报告。"""

    skill: str
    configured_path: str
    resolved_path: str
    commit: str

    def as_dict(self) -> dict:
        return {
            "skill": self.skill,
            "configured_path": self.configured_path,
            "resolved_path": self.resolved_path,
            "commit": self.commit,
        }


def describe_origin(name: str) -> SkillOrigin:
    configured = skill_dir(name)
    try:
        resolved = configured.resolve()
    except OSError:
        resolved = configured
    return SkillOrigin(
        skill=name,
        configured_path=str(configured),
        resolved_path=str(resolved),
        commit=_git_commit(resolved),
    )


FONT_MAP_ENV = "FANQIE_FONT_MAP_FILE"
PROJECT_FONT_MAP = PROJECT_SKILLS / "references" / "fanqie-font-map.json"
FONT_MAP_CANDIDATES = (
    ("references", "fanqie-font-map.json"),
    ("assets", "fanqie-font-map.json"),
    ("references", "fanqie_font_map.json"),
)


def font_map_path() -> pathlib.Path:
    """番茄榜单字体对照表的位置。

    优先用本项目自己的 `skills/references/fanqie-font-map.json`（入库，不受上游
    更新影响）；其次才看 skill 目录里是否随 skill 携带；`FANQIE_FONT_MAP_FILE`
    可临时覆盖。
    """

    override = (os.environ.get(FONT_MAP_ENV) or "").strip()
    if override:
        path = pathlib.Path(override)
        if not path.is_file():
            raise SkillSourceError(f"{FONT_MAP_ENV} 指向的文件不存在：{path}")
        return path
    if PROJECT_FONT_MAP.is_file():
        return PROJECT_FONT_MAP
    try:
        root = skill_dir("story-long-scan")
    except SkillSourceError:
        root = None
    checked = [str(PROJECT_FONT_MAP)]
    if root is not None:
        for parts in FONT_MAP_CANDIDATES:
            path = root.joinpath(*parts)
            checked.append(str(path))
            if path.is_file():
                return path
    raise SkillSourceError(
        "未找到番茄字体对照表；已检查：" + "；".join(checked)
        + f"。请放在 {PROJECT_FONT_MAP}，或用 {FONT_MAP_ENV} 指定。"
    )
