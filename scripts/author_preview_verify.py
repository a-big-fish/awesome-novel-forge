"""只读作者端预览：逐章打开预览页，核对标题和本地段落是否真实可读。

必须用 fanqie-auto-publish 的 venv Python 运行；连接它已有的专用 Chrome，
不登录、不提交、不修改平台。输出脱敏核验摘要 JSON。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    args = parser.parse_args()
    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    output = {"ok": True, "book_id": data["book_id"], "checks": [], "screenshot": None}
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(data["cdp_url"])
        context = browser.contexts[0]
        for chapter in data["chapters"]:
            page = context.new_page()
            try:
                number = int(chapter["chapter_no"])
                url = data["base_url"].rstrip("/") + f"/main/writer/preview/{data['book_id']}&{chapter['remote_id']}"
                page.goto(url, wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(1300)
                text = page.locator("body").inner_text()
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                heading = lines[0] if lines else ""
                expected_heading = f"第{number}章 {chapter['title']}".strip()
                position = 0
                missing = []
                paragraphs = chapter.get("paragraphs") or []
                for paragraph in paragraphs:
                    needle = paragraph.strip()
                    found = text.find(needle, position)
                    if found < 0:
                        missing.append(needle[:30])
                    else:
                        position = found + len(needle)
                ok = bool(paragraphs) and heading == expected_heading and not missing
                output["checks"].append({
                    "chapter_no": number, "remote_id": chapter["remote_id"],
                    "heading": heading, "expected_heading": expected_heading,
                    "paragraphs": len(paragraphs), "matched_in_order": len(paragraphs) - len(missing),
                    "missing_preview": missing[:3], "body_chars": len(text), "ok": ok,
                })
                if number == 1 and not output["screenshot"]:
                    shot = Path(data["artifact_dir"]) / "author-preview-chapter-001.png"
                    shot.parent.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(shot), full_page=True)
                    output["screenshot"] = str(shot)
            except Exception as exc:
                output["checks"].append({"chapter_no": chapter.get("chapter_no"), "remote_id": chapter.get("remote_id"),
                                         "ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]})
            finally:
                page.close()
    output["ok"] = bool(output["checks"]) and all(c.get("ok") for c in output["checks"])
    print(json.dumps(output, ensure_ascii=False))
    return 0 if output["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
