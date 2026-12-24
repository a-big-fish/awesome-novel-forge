# -*- coding: utf-8 -*-
"""M0 端到端演练:建书 → 入队第 1 批 → 红牌自动返修 → 到达轮次上限 → 人工确认 → 归档 commit。
全程 MockRunner,不调真 codex。MVP 审批只确认不驳回(见 README),因此这里模拟 approve。"""
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from orchestrator import state
from worker.runner import MockRunner
from worker.engine import BatchEngine, wf_config_chapters
from scripts.new_book import create_book

ROOT = pathlib.Path(__file__).resolve().parents[1]
DB = ROOT / "db" / "pen.db"
con = state.connect(DB); state.init_db(con)

book = state.latest_book(con)
if not book or book["title"] != "雾锁长河":
    book_id, book_dir = create_book("雾锁长河", 300000)
    book = dict(con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
book_dir = pathlib.Path(book["dir"])

wf_id = state.create_workflow(con, book["id"], "batch", volume=1, batch=1,
    config={"chapters": [1, 2, 3, 4], "batch": {"loop_max": 2}})
print(f"[1] 批工作流 #{wf_id} 入队(第1卷 第1批 ch01-04,循环上限2,预算15元)")

wf = state.get_workflow(con, wf_id)
eng = BatchEngine(con, book, wf, MockRunner())
st = eng.run_until_halt()
wf = state.get_workflow(con, wf_id)
ap = state.pending_approval(con, wf_id)
print(f"[2] 流水线停在: {st}")
print(f"    原因: {json.loads(ap['payload_json'])['reason']}")
print(f"    红牌: {json.loads(ap['payload_json'])['red_cards']}")

print("[3] 模拟人工审批:确认本批,继续下一批(MVP 只确认,不驳回)")
state.decide_approval(con, ap["id"], "approved", "轮次已达上限,人工确认归档")
eng = BatchEngine(con, book, state.get_workflow(con, wf_id), MockRunner())
st = eng.run_until_halt()
wf = state.get_workflow(con, wf_id)
print(f"[4] 流水线终态: {st}")

print("[5] 本批事件时间线:")
for e in reversed(state.events(con, wf_id, 30)):
    p = json.loads(e["payload_json"] or "{}")
    extra = f" {p['role']}" if "role" in p else ""
    extra += f" {p.get('reason','')}" if p.get("reason") else ""
    print(f"    {e['ts']}  {e['type']:<18}{extra}")

words = state.book_words(con, book["id"])
cost = state.batch_cost(con, wf_id)
print(f"[6] 本批字数 {words} · 成本 {cost:.2f} 元 · git log:")
r = __import__("subprocess").run(["git", "log", "--oneline"], cwd=book_dir,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
print("    " + r.stdout.strip().replace("\n", "\n    "))
print(f"[7] 反馈包: {book_dir / '审稿反馈' / '第01批_01-04章反馈汇总.md'}")
