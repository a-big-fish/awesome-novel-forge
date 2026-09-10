# -*- coding: utf-8 -*-
"""重建一份停在人工审批门的 UI 演示数据。"""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from orchestrator import state
from worker.runner import MockRunner
from worker.engine import BatchEngine
from scripts.new_book import create_book


def seed(db_path):
    con = state.connect(db_path); state.init_db(con)
    book_id, book_dir = create_book("雾锁长河", 300000,
                                    novels_root=r"E:\novels", db_path=db_path)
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
