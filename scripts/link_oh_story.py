# -*- coding: utf-8 -*-
"""把本机安装的 oh-story skills 联接进本项目的 `skills/oh-story`。

本项目的规范来源全部走本仓库的 `skills/`：

    skills/
    ├── references/          本项目自己的参考文件（如番茄字体对照表），入库
    └── oh-story  ->  <本机 oh-story 的 skills 目录>    联接，不入库

这样上游 oh-story 更新或重装都不影响本项目自己的文件；只要重新指向新的
安装目录，采集脚本与规范就整体热更换。

用法：
    python scripts/link_oh_story.py --status
    python scripts/link_oh_story.py                     # 自动探测本机已装位置
    python scripts/link_oh_story.py --source <skills 目录>
    python scripts/link_oh_story.py --remove
"""

from __future__ import annotations

import argparse
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
LINK = ROOT / "skills" / "oh-story"
REQUIRED = ("story-long-scan", "story-short-scan")
HOST_CANDIDATES = ((".dsh", "skills"), (".codex", "skills"), (".claude", "skills"))


def _is_skills_root(path: pathlib.Path) -> bool:
    return all((path / name / "SKILL.md").is_file() for name in REQUIRED)


def link_target(path: pathlib.Path) -> str:
    """返回联接指向的真实路径；不是联接则返回空串。"""

    if not path.exists():
        return ""
    try:
        if path.is_symlink():
            return str(path.resolve())
    except OSError:
        pass
    if sys.platform == "win32":
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"(Get-Item -LiteralPath '{path}' -Force).Target"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
            )
            target = (result.stdout or "").strip()
            return target if result.returncode == 0 else ""
        except Exception:
            return ""
    return ""


def detect_host_source() -> pathlib.Path | None:
    """从本机已装的 skill 联接反查 oh-story 的 skills 目录。"""

    home = pathlib.Path(os.environ.get("USERPROFILE") or pathlib.Path.home())
    for parts in HOST_CANDIDATES:
        probe = home.joinpath(*parts, REQUIRED[0])
        target = link_target(probe)
        if target:
            resolved = pathlib.Path(target)
            if _is_skills_root(resolved.parent):
                return resolved.parent
        root = home.joinpath(*parts)
        if _is_skills_root(root):
            return root
    return None


def _remove_link(path: pathlib.Path) -> None:
    """只删联接本身，不动目标内容。"""

    if not path.exists():
        return
    if sys.platform == "win32":
        path.rmdir()          # 目录联接用 rmdir 只摘链接
    else:
        path.unlink()


def _create_link(path: pathlib.Path, target: pathlib.Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(target)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0:
            raise RuntimeError(f"mklink 失败：{result.stdout} {result.stderr}")
    else:
        os.symlink(target, path, target_is_directory=True)


def status() -> int:
    target = link_target(LINK)
    if target and _is_skills_root(pathlib.Path(target)):
        print(f"OK: {LINK} -> {target}")
        return 0
    if LINK.exists() and not target:
        print(f"WARN: {LINK} 存在但不是联接（或指向失效）；请先移除再重建")
    else:
        print(f"MISSING: {LINK} 不存在")
    source = detect_host_source()
    print(f"本机可探测的来源：{source or '未找到'}")
    print("运行 `python scripts/link_oh_story.py` 建立联接")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="把本机 oh-story 联接进本项目 skills/")
    parser.add_argument("--status", action="store_true", help="只查看当前联接状态")
    parser.add_argument("--source", type=pathlib.Path, help="oh-story 的 skills 目录")
    parser.add_argument("--remove", action="store_true", help="移除联接（不动目标）")
    args = parser.parse_args()

    if args.status:
        return status()

    if args.remove:
        _remove_link(LINK)
        print(f"已移除联接 {LINK}")
        return 0

    source = args.source or detect_host_source()
    if not source:
        print("未找到可用的 oh-story skills 目录；用 --source 指定", file=sys.stderr)
        return 1
    source = source.expanduser().resolve()
    if not _is_skills_root(source):
        missing = [name for name in REQUIRED if not (source / name / "SKILL.md").is_file()]
        print(f"{source} 不是有效的 oh-story skills 目录，缺少：{', '.join(missing)}", file=sys.stderr)
        return 1

    _remove_link(LINK)
    _create_link(LINK, source)
    print(f"已联接 {LINK} -> {source}")
    return status()


if __name__ == "__main__":
    raise SystemExit(main())
