"""离线重解析番茄采集时留下的标题诊断快照。

用法：python -m market.collectors.fanqie_reparse <work_dir> [--map 字体表.json] [--apply]
默认只生成 raw/reparsed-titles.json；--apply 会备份并修订原始榜单 Markdown。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import shutil
from datetime import datetime

from market.collectors.fanqie import _decode_rank_title
from market.skill_source import font_map_path


def _apply_title(fact_file: pathlib.Path, book_id: str, title: str, raw_dir: pathlib.Path) -> int:
    fact_file = fact_file.resolve()
    if not fact_file.is_relative_to(raw_dir.resolve()) or not fact_file.is_file():
        raise ValueError(f"原始榜单文件不存在或超出任务目录: {fact_file}")
    lines = fact_file.read_text(encoding="utf-8").splitlines(keepends=True)
    changed = 0
    for index, line in enumerate(lines):
        if line.strip() != f"**bookId：** {book_id}":
            continue
        for heading in range(index - 1, -1, -1):
            if lines[heading].startswith("## "):
                break
            if lines[heading].startswith("### #"):
                if "（标题待解析）" in lines[heading]:
                    lines[heading] = lines[heading].replace("（标题待解析）", title, 1)
                    if heading + 1 < len(lines):
                        lines[heading + 1] = lines[heading + 1].replace(
                            "**标题诊断快照：**", "**重解析来源快照：**", 1
                        )
                    changed += 1
                break
    if changed:
        headings = [line for line in lines if line.startswith("### #")]
        remaining = sum("（标题待解析）" in line for line in headings)
        resolved = len(headings) - remaining
        quality = "[OK]" if headings and resolved / len(headings) >= 0.5 else "[标题解析异常]"
        for index, line in enumerate(lines):
            ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            if line.startswith("- 标题解析："):
                lines[index] = f"- 标题解析：成功 {resolved} / 共 {len(headings)}{ending}"
            elif line.startswith("- 标题待处理快照："):
                lines[index] = f"- 标题待处理快照：{remaining}{ending}"
            elif line.startswith("- 数据质量："):
                lines[index] = f"- 数据质量：{quality}{ending}"
        backup = fact_file.with_suffix(fact_file.suffix + ".before-reparse.bak")
        if not backup.exists():
            shutil.copy2(fact_file, backup)
        fact_file.write_text("".join(lines), encoding="utf-8")
    return changed


def reparse(work_dir: pathlib.Path, map_path: pathlib.Path | None = None,
            *, apply: bool = False) -> dict:
    raw_dir = pathlib.Path(work_dir).resolve() / "raw"
    table = json.loads(pathlib.Path(map_path or font_map_path()).read_text(encoding="utf-8"))
    font_map = {chr(int(code, 16)): char for code, char in table["mapping"].items()}
    resolved, unresolved = [], []
    for path in sorted((raw_dir / "unresolved").rglob("unresolved-*.json")):
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        book_id = str(snapshot.get("book_id") or "")
        item = {"book_id": book_id, "snapshot": str(path.resolve())}
        font_file = pathlib.Path(snapshot.get("font_file") or "")
        if font_file.is_file():
            actual_hash = hashlib.sha256(font_file.read_bytes()).hexdigest()
            verified = actual_hash == snapshot.get("font_sha256") == table["sha256"]
        else:
            verified = (snapshot.get("font_verified") is True
                        and snapshot.get("font_sha256") == table["sha256"]
                        and snapshot.get("font_url") == table.get("font_url"))
        if not verified:
            item["reason"] = "快照字体与对照表版本不符"
            unresolved.append(item)
            continue
        title = _decode_rank_title(snapshot.get("rank_title", ""), font_map)
        if not title:
            item["reason"] = "当前对照表仍缺少标题字符"
            unresolved.append(item)
            continue
        item["title"] = title
        rank_record = snapshot.get("rank_record") or {}
        item["author"] = _decode_rank_title(rank_record.get("author", ""), font_map)
        item["abstract"] = _decode_rank_title(rank_record.get("abstract", ""), font_map)
        if apply:
            try:
                item["updated_headings"] = _apply_title(
                    pathlib.Path(snapshot["fact_file"]), book_id, title, raw_dir
                )
            except Exception as exc:
                item["apply_error"] = str(exc)
        resolved.append(item)
    result = {
        "generated_at": datetime.now().astimezone().isoformat(),
        "font_map": str(pathlib.Path(map_path).resolve()),
        "applied": apply,
        "resolved": resolved,
        "unresolved": unresolved,
    }
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "reparsed-titles.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="用已核验字体表离线重解析番茄标题诊断快照")
    parser.add_argument("work_dir", type=pathlib.Path, help="含 raw 子目录的平台任务工作目录")
    parser.add_argument("--map", dest="map_path", type=pathlib.Path, default=None,
                        help="字体表路径；默认读本机 skill 携带的对照表")
    parser.add_argument("--apply", action="store_true", help="备份并修订原始榜单 Markdown 中的待解析标题")
    args = parser.parse_args()
    result = reparse(args.work_dir, args.map_path, apply=args.apply)
    print(f"已解析 {len(result['resolved'])} 本；仍待处理 {len(result['unresolved'])} 本")


if __name__ == "__main__":
    main()
