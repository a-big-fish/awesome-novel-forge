# -*- coding: utf-8 -*-
"""重建一份停在人工审批门的 UI 演示数据。"""
import pathlib, shutil, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from orchestrator import state
from worker.runner import MockRunner
from worker.engine import BatchEngine
from scripts.new_book import create_book


def _cleanup_legacy_demo_dirs(book_dir):
    # 兼容旧 mock 产物:新结构为章节单文件 + 男女读者子目录。
    legacy_dirs = ("正文章节/v01", "读者反馈/b01", "审稿反馈/b01")
    for rel in legacy_dirs:
        p = pathlib.Path(book_dir) / rel
        if p.exists():
            shutil.rmtree(p)
    aggregate = pathlib.Path(book_dir) / "正文章节" / "第01卷" / "01-04章.md"
    if aggregate.exists():
        aggregate.unlink()
    flat_reader_dir = pathlib.Path(book_dir) / "读者反馈"
    if flat_reader_dir.exists():
        for p in flat_reader_dir.glob("第*批_*阅读体验_*.md"):
            p.unlink()


def seed(db_path):
    con = state.connect(db_path); state.init_db(con)
    book_id, book_dir = create_book("雾锁长河", 300000,
                                    novels_root=r"E:\novels", db_path=db_path)
    _cleanup_legacy_demo_dirs(book_dir)
    book = dict(con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
    wf_id = state.create_workflow(con, book_id, "batch", 1, 1,
                                  {"chapters": [1, 2, 3, 4], "batch": {"loop_max": 2}})
    engine = BatchEngine(con, book, state.get_workflow(con, wf_id), MockRunner())
    status = engine.run_until_halt()
    con.close()
    return book_id, wf_id, status


if __name__ == "__main__":
    db = pathlib.Path(__file__).resolve().parents[1] / "db" / "ui-demo.db"
    if db.exists():
        db.unlink()
    print(seed(db))
