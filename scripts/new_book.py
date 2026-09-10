# -*- coding: utf-8 -*-
"""建书:生成作品工作区目录树 + book.json + git init + 注册 DB。
用法:python scripts/new_book.py --title 雾锁长记 --target-words 300000"""
import argparse, json, pathlib, subprocess, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from orchestrator import state

DIRS = ["世界观", "角色档案", "大纲", "风格指南", "正文章节", "读者反馈", "审稿反馈"]

ROOT_FILES = {
    "_创作进程.md": "# 创作进程\n\n- 记录批次、修订轮次、人工确认与整卷优化状态。\n",
    "_记忆文档.md": "# 记忆文档\n\n- 作者跨批复用的压缩记忆:前情、伏笔、人物当前状态。\n",
    "全书简介.md": "# 全书简介\n\n- 一段可对外展示的故事简介。\n",
    "作品信息.md": "# 作品信息\n\n- 标题、目标平台、目标字数、标签、卷批配置。\n",
    "拆书总纲.md": "# 拆书总纲\n\n- 融合爆款的结构要素,不复制原文表达。\n",
}

def create_book(title, target_words=300000, novels_root=r"E:\novels", db_path=None):
    book_dir = pathlib.Path(novels_root) / title
    if not book_dir.exists():
        book_dir.mkdir(parents=True)
        subprocess.run(["git", "init"], cwd=book_dir, capture_output=True, text=True, encoding="utf-8", errors="replace")
    for d in DIRS:
        (book_dir / d).mkdir(parents=True, exist_ok=True)
    for name, content in ROOT_FILES.items():
        f = book_dir / name
        if not f.exists():
            f.write_text(content, encoding="utf-8")
    cfg = json.loads((pathlib.Path(__file__).resolve().parents[1] / "defaults.json")
                     .read_text(encoding="utf-8"))
    (book_dir / "book.json").write_text(
        json.dumps({"book": {"title": title, "target_words": target_words}, **cfg},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    if book_dir.joinpath(".git").exists():
        subprocess.run(["git", "add", "-A"], cwd=book_dir, capture_output=True)
        subprocess.run(["git", "-c", "user.name=pen", "-c", "user.email=pen@local",
                        "commit", "-m", "init: 工作区初始化"], cwd=book_dir, capture_output=True, text=True, encoding="utf-8", errors="replace")
    db_path = db_path or (pathlib.Path(__file__).resolve().parents[1] / "db" / "pen.db")
    con = state.connect(db_path); state.init_db(con)
    book_id = state.create_book(con, title, book_dir, target_words, cfg)
    con.close()
    return book_id, book_dir

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", required=True)
    ap.add_argument("--target-words", type=int, default=300000)
    a = ap.parse_args()
    book_id, book_dir = create_book(a.title, a.target_words)
    print(f"书已建档: id={book_id} dir={book_dir}")
