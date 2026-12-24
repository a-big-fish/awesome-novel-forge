"""以发布助手的原解析器读取书稿摘要；必须使用发布助手项目的 Python 环境运行。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fanqie.config import Config
from fanqie.errors import FanqieError
from fanqie.parser import discover, parse_book


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("book_dir")
    args = parser.parse_args()
    try:
        root, body = discover(Path(args.book_dir))
        chapters = parse_book(body, Config())
    except FanqieError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "error": exc.message}, ensure_ascii=False))
        return 2
    print(json.dumps({
        "ok": True,
        "book_dir": str(root),
        "body": str(body),
        "chapters": [
            {
                "number": c.number, "title": c.title, "volume": c.volume,
                "source": str(c.source), "digest": c.digest,
                "paragraph_count": len(c.paragraphs), "han_count": c.han_count,
                "issues": [{"code": i.code, "message": i.message, "blocking": i.blocking} for i in c.issues],
            }
            for c in chapters
        ],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
