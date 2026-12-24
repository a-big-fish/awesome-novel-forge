"""从固定的 oh-story-personal-dev Git 提交生成项目内不可变技能快照。

这是构建/升级基线时的显式脚本，不是流水线运行入口。默认拒绝覆盖已存在目录；
确需重建时由开发者明确传 `--force`，并会重新走基线验收。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline import skills_pin as pin  # noqa: E402


CUSTOMIZATIONS = [
    "写作 AI 风险及雷点总结（review-memory），并与审稿/去味流程联动",
    "正文段间空行、段首两个全角空格的格式规则",
    "移除自动卷目录识别与自动存储迁移；正文按平铺结构维护",
]


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        timeout=60,
    )
    return completed.stdout.strip()


def materialize(source_repo: Path, target: Path, *, force: bool = False) -> Path:
    source_repo = source_repo.resolve()
    target = target.resolve()
    head = _git(source_repo, "rev-parse", "HEAD")
    if head != pin.BASELINE_COMMIT:
        raise pin.SkillIntegrityError(
            f"来源 HEAD {head} 与固定基线 {pin.BASELINE_COMMIT} 不一致；"
            "换基线需先由作者确认并更新 pipeline.skills_pin"
        )
    if _git(source_repo, "status", "--porcelain"):
        raise pin.SkillIntegrityError("来源工作树不干净；不得从未提交内容制作固定基线")
    tree = _git(source_repo, "rev-parse", "HEAD:skills")
    if tree != pin.BASELINE_SKILLS_TREE:
        raise pin.SkillIntegrityError(f"skills 树 {tree} 与固定基线不一致")
    if target.exists():
        if not force:
            raise FileExistsError(f"目标已存在，拒绝覆盖：{target}")
        if target != pin.VENDOR_DIR:
            raise ValueError(f"--force 只允许重建已登记的固定 vendor 目标：{pin.VENDOR_DIR}")
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".pin-staging-", dir=target.parent))
    archive = staging / "source-skills.zip"
    extracted = staging / "tree"
    try:
        subprocess.run(
            [
                "git",
                "-C",
                str(source_repo),
                "archive",
                "--format=zip",
                f"--output={archive}",
                pin.BASELINE_COMMIT,
                "skills",
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(extracted)
        (staging_tree := extracted / "skills").is_dir() or (_ for _ in ()).throw(
            pin.SkillIntegrityError("归档缺少 skills 目录")
        )
        built = staging / "snapshot"
        built.mkdir()
        shutil.copytree(staging_tree, built / "skills")
        (built / "UPSTREAM_LICENSE").write_bytes(
            subprocess.run(
                ["git", "-C", str(source_repo), "show", f"{pin.BASELINE_COMMIT}:LICENSE"],
                capture_output=True,
                check=True,
                timeout=30,
            ).stdout
        )
        (built / "PERSONAL-DEVELOPMENT.md").write_bytes(
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(source_repo),
                    "show",
                    f"{pin.BASELINE_COMMIT}:PERSONAL-DEVELOPMENT.md",
                ],
                capture_output=True,
                check=True,
                timeout=30,
            ).stdout
        )
        provenance = {
            "schema_version": 1,
            "snapshot_id": pin.SNAPSHOT_ID,
            "display_name": pin.DISPLAY_NAME,
            "personal_fork": True,
            "upstream_notice": "非上游原版 oh-story，含个人开发分支的自定义改动。",
            "declared_version": pin.BASELINE_VERSION,
            "source_repository": pin.SOURCE_REPO,
            "source_branch": pin.BASELINE_BRANCH,
            "source_commit": pin.BASELINE_COMMIT,
            "skills_tree": pin.BASELINE_SKILLS_TREE,
            "upstream_base_commit": pin.UPSTREAM_BASE_COMMIT,
            "upstream_source": pin.UPSTREAM_SOURCE,
            "license": "MIT (UPSTREAM_LICENSE)",
            "customizations": CUSTOMIZATIONS,
            "manifest": pin.MANIFEST_NAME,
            "source_doc": "PERSONAL-DEVELOPMENT.md",
        }
        (built / pin.PROVENANCE_NAME).write_text(
            json.dumps(provenance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        manifest = pin.write_manifest(built)
        # 构建阶段先按刚生成的清单校验内容；外层清单摘要由代码常量固定。
        pin.verify_snapshot(built, manifest_sha256=pin.sha256_file(manifest))
        if target.exists():
            backup = staging / "previous"
            os.replace(target, backup)
        os.replace(built, target)
        return target
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="物化固定 oh-story-personal-dev 技能快照")
    parser.add_argument("--source", type=Path, default=Path(pin.SOURCE_REPO))
    parser.add_argument("--target", type=Path, default=pin.VENDOR_DIR)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    target = materialize(args.source, args.target, force=args.force)
    print(f"snapshot={target}")
    print(f"manifest_sha256={pin.sha256_file(target / pin.MANIFEST_NAME)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
