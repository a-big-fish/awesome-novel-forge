"""固定 oh-story-personal-dev 快照的加载、完整性清单与校验。

该模块只处理“读到的是不是固定个人定制基线”，不实现写作规则。流水线中的
技能路径必须经 :func:`load_project_snapshot` 获得，不能从环境变量或全局技能目录
回退。snapshot 内不含缓存与运行产物，运行时子进程应禁用 Python 字节码写入。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
SNAPSHOT_ID = "oh-story-personal-dev@8b187a7aa68ac38da1741985dde9a8c0d11d5afb"
DISPLAY_NAME = "oh-story-personal-dev 个人定制基线"
BASELINE_COMMIT = "8b187a7aa68ac38da1741985dde9a8c0d11d5afb"
BASELINE_VERSION = "0.13.4"
BASELINE_BRANCH = "codex/personal-dev"
BASELINE_SKILLS_TREE = "cf6a3a4833063296de1734555c44391f99731b38"
UPSTREAM_BASE_COMMIT = "e3cee31c1eeb40e1060dc7a48c302d1d60303ff5"
UPSTREAM_SOURCE = "zenstory-ai/oh-story-claudecode"
SOURCE_REPO = r"E:\Practice\oh-story-personal-dev"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = PROJECT_ROOT / "vendor" / "oh-story-personal-dev"
MANIFEST_NAME = "skills.sha256.json"
PROVENANCE_NAME = "provenance.json"

# 由仓库内已提交的 skills.sha256.json 生成；用于阻止清单与内容一起被悄悄替换。
# 清单本身的摘要和快照树清单分开固定。
EXPECTED_MANIFEST_SHA256 = "9bba814db789bf845004039162e61e6884a9e6d42de03d0c7ed80e0d398a84d3"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_REL = re.compile(r"^[^/\\][^\\]*$")


class SkillIntegrityError(RuntimeError):
    """固定技能包缺失、被改动、带缓存或来源标识不符。"""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_bytes(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def build_manifest(snapshot_root: Path) -> dict[str, Any]:
    """为已物化的 snapshot 生成确定性清单（不修改内容）。"""

    root = Path(snapshot_root).resolve()
    skills = root / "skills"
    if not skills.is_dir():
        raise SkillIntegrityError(f"固定技能目录不存在：{skills}")
    entries: list[dict[str, Any]] = []
    for path in sorted(skills.rglob("*"), key=lambda p: p.relative_to(skills).as_posix()):
        if path.is_symlink():
            raise SkillIntegrityError(f"固定技能包不允许符号链接：{path}")
        if path.is_file():
            stat = path.stat()
            entries.append(
                {
                    "path": path.relative_to(skills).as_posix(),
                    "size": stat.st_size,
                    "sha256": sha256_file(path),
                }
            )
    if not entries:
        raise SkillIntegrityError("固定技能目录为空")
    return {
        "schema_version": SCHEMA_VERSION,
        "snapshot_id": SNAPSHOT_ID,
        "display_name": DISPLAY_NAME,
        "declared_version": BASELINE_VERSION,
        "personal_fork": True,
        "upstream_notice": "非上游原版 oh-story，含个人开发分支的自定义改动。",
        "source": {
            "branch": BASELINE_BRANCH,
            "commit": BASELINE_COMMIT,
            "skills_tree": BASELINE_SKILLS_TREE,
            "upstream_base_commit": UPSTREAM_BASE_COMMIT,
            "upstream_source": UPSTREAM_SOURCE,
        },
        "file_count": len(entries),
        "total_size": sum(item["size"] for item in entries),
        "files": entries,
    }


def write_manifest(snapshot_root: Path) -> Path:
    root = Path(snapshot_root).resolve()
    manifest = build_manifest(root)
    target = root / MANIFEST_NAME
    target.write_bytes(_json_bytes(manifest))
    return target


def _validate_manifest(manifest: Any) -> list[dict[str, Any]]:
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise SkillIntegrityError("固定技能清单格式或版本无效")
    expected = {
        "snapshot_id": SNAPSHOT_ID,
        "declared_version": BASELINE_VERSION,
        "personal_fork": True,
    }
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise SkillIntegrityError(f"固定技能清单身份不符：{key}")
    source = manifest.get("source") or {}
    for key, value in {
        "branch": BASELINE_BRANCH,
        "commit": BASELINE_COMMIT,
        "skills_tree": BASELINE_SKILLS_TREE,
    }.items():
        if source.get(key) != value:
            raise SkillIntegrityError(f"固定技能清单来源不符：{key}")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise SkillIntegrityError("固定技能清单没有文件")
    seen: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise SkillIntegrityError("固定技能清单条目无效")
        rel = entry.get("path")
        if (
            not isinstance(rel, str)
            or not rel
            or not _SAFE_REL.match(rel)
            or ".." in Path(rel).parts
            or "\\" in rel
            or rel in seen
        ):
            raise SkillIntegrityError(f"固定技能清单路径无效或重复：{rel!r}")
        if (
            not isinstance(entry.get("size"), int)
            or entry["size"] < 0
            or not isinstance(entry.get("sha256"), str)
            or not _SHA256.match(entry["sha256"])
        ):
            raise SkillIntegrityError(f"固定技能清单条目字段无效：{rel}")
        seen.add(rel)
    if manifest.get("file_count") != len(files):
        raise SkillIntegrityError("固定技能清单 file_count 不一致")
    if manifest.get("total_size") != sum(e["size"] for e in files):
        raise SkillIntegrityError("固定技能清单 total_size 不一致")
    return files


def verify_snapshot(snapshot_root: Path, *, manifest_sha256: str | None = None) -> dict[str, Any]:
    """核验 snapshot 的清单与每个文件；成功返回已解析的 manifest。

    `manifest_sha256` 省略时使用代码里的已固定摘要；仅生成清单的构建步骤可显式
    传入 ``build_manifest`` 暂不校验外层摘要。运行时不提供关闭完整性校验的开关。
    """

    root = Path(snapshot_root).resolve()
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file() or manifest_path.is_symlink():
        raise SkillIntegrityError(f"缺少固定技能清单：{manifest_path}")
    raw = manifest_path.read_bytes()
    actual_manifest_sha = sha256_bytes(raw)
    expected_manifest_sha = (
        EXPECTED_MANIFEST_SHA256 if manifest_sha256 is None else manifest_sha256
    )
    if expected_manifest_sha and actual_manifest_sha != expected_manifest_sha:
        raise SkillIntegrityError("固定技能清单摘要与代码基线不符")
    if manifest_sha256 is None and not expected_manifest_sha:
        raise SkillIntegrityError("运行时固定技能清单摘要尚未设置")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SkillIntegrityError("固定技能清单不是有效 JSON") from exc
    entries = _validate_manifest(manifest)
    skills = root / "skills"
    if not skills.is_dir() or skills.is_symlink():
        raise SkillIntegrityError(f"固定技能目录无效：{skills}")

    expected_paths = {entry["path"] for entry in entries}
    actual_paths: set[str] = set()
    for path in skills.rglob("*"):
        if path.is_symlink():
            raise SkillIntegrityError(f"固定技能包含不允许的符号链接：{path}")
        if path.is_file():
            actual_paths.add(path.relative_to(skills).as_posix())
    if actual_paths != expected_paths:
        missing = sorted(expected_paths - actual_paths)[:5]
        extra = sorted(actual_paths - expected_paths)[:5]
        raise SkillIntegrityError(f"固定技能文件集合不一致；缺少={missing}，额外={extra}")
    for entry in entries:
        path = skills.joinpath(*entry["path"].split("/"))
        if not path.resolve().is_relative_to(skills.resolve()):
            raise SkillIntegrityError(f"固定技能路径越界：{entry['path']}")
        if path.stat().st_size != entry["size"] or sha256_file(path) != entry["sha256"]:
            raise SkillIntegrityError(f"固定技能内容与清单不符：{entry['path']}")
    return manifest


def reset_manifest_digest(snapshot_root: Path) -> str:
    """构建阶段生成清单并返回摘要；生产运行时不应调用。"""

    target = write_manifest(snapshot_root)
    return sha256_file(target)


@dataclass(frozen=True)
class PinnedSkillSnapshot:
    """已校验、可读的固定技能快照。"""

    root: Path
    manifest: dict[str, Any]

    @property
    def skills_root(self) -> Path:
        return self.root / "skills"

    @property
    def snapshot_id(self) -> str:
        return self.manifest["snapshot_id"]

    def label(self) -> str:
        source = self.manifest["source"]
        return (
            f"{self.manifest['display_name']}（声明版本 {self.manifest['declared_version']}，"
            f"提交 {source['commit'][:7]}；非上游原版，含自定义改动）"
        )

    def skill_dir(self, name: str) -> Path:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name or ""):
            raise SkillIntegrityError(f"技能名无效：{name!r}")
        path = self.skills_root / name
        if not (path / "SKILL.md").is_file():
            raise SkillIntegrityError(f"固定技能包不包含技能：{name}")
        return path

    def skill_file(self, name: str, *parts: str) -> Path:
        base = self.skill_dir(name).resolve()
        target = base.joinpath(*parts).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            raise SkillIntegrityError(f"固定技能文件不存在或越界：{name}/{'/'.join(parts)}")
        return target

    def child_environment(self, base: dict[str, str] | None = None) -> dict[str, str]:
        """给技能子进程的环境：禁止在只读快照里写 pycache，不注入外部技能根。"""

        env = dict(os.environ if base is None else base)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env


def load_snapshot(snapshot_root: Path, *, verify: bool = True) -> PinnedSkillSnapshot:
    root = Path(snapshot_root).resolve()
    if verify:
        manifest = verify_snapshot(root)
    else:
        manifest = json.loads((root / MANIFEST_NAME).read_text(encoding="utf-8"))
    return PinnedSkillSnapshot(root=root, manifest=manifest)


def load_project_snapshot(project_root: Path | None = None, *, verify: bool = True) -> PinnedSkillSnapshot:
    """只解析项目内固定包；没有环境变量/全局 skills 回退。"""

    base = Path(project_root).resolve() if project_root else PROJECT_ROOT
    return load_snapshot(base / "vendor" / "oh-story-personal-dev", verify=verify)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验或生成固定技能 snapshot 清单")
    parser.add_argument("action", choices=["verify", "describe", "build-manifest"])
    parser.add_argument("--snapshot", type=Path, default=VENDOR_DIR)
    args = parser.parse_args(argv)
    if args.action == "build-manifest":
        target = write_manifest(args.snapshot)
        print(f"manifest={target}")
        print(f"sha256={sha256_file(target)}")
        return 0
    try:
        if args.action == "describe":
            snap = load_snapshot(args.snapshot, verify=False)
            print(snap.label())
            print(f"snapshot_id={snap.snapshot_id}")
            print(f"files={snap.manifest['file_count']}")
            return 0
        manifest = verify_snapshot(args.snapshot)
    except SkillIntegrityError as exc:
        print(f"FAIL: {exc}")
        return 2
    print(f"OK: {DISPLAY_NAME} {BASELINE_VERSION}@{BASELINE_COMMIT[:7]} files={manifest['file_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
