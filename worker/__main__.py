# -*- coding: utf-8 -*-
"""常驻 worker 入口(M0 为同步逐步;M1 换真 runner 后改为轮询 + 并发 fanout)。
用法:python -m worker --book 雾锁长河 [--db db/pen.db]"""
import argparse, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from orchestrator import state
from worker.runner import MockRunner
from worker.engine import BatchEngine

p = argparse.ArgumentParser()
p.add_argument("--book", required=True)
p.add_argument("--db", default=str(pathlib.Path(__file__).resolve().parents[1] / "db" / "pen.db"))
args = p.parse_args()

con = state.connect(args.db)
book = state.latest_book(con)
assert book and book["title"] == args.book, "书不存在,先跑 scripts/new_book.py"
wf = con.execute("SELECT * FROM workflows WHERE book_id=? ORDER BY id DESC LIMIT 1",
                 (book["id"],)).fetchone()
BatchEngine(con, dict(book), dict(wf), MockRunner()).run_until_halt()
print("halt:", wf["state"] if isinstance(wf, dict) else dict(wf)["state"])
