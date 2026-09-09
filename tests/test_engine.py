# -*- coding: utf-8 -*-
import json, tempfile, unittest, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from orchestrator import state
from worker.runner import MockRunner
from worker.engine import BatchEngine
from scripts.new_book import create_book

class TestBatchEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db = pathlib.Path(self.tmp.name) / "test.db"
        self.con = state.connect(db); state.init_db(self.con)
        self.book_id, self.book_dir = create_book("测试书", 100000,
                                                  novels_root=self.tmp.name,
                                                  db_path=db)
        book = dict(self.con.execute("SELECT * FROM books WHERE id=?", (self.book_id,)).fetchone())
        self.wf_id = state.create_workflow(self.con, self.book_id, "batch", 1, 1,
                                           {"chapters": [1, 2, 3, 4]})
        self.engine = BatchEngine(self.con, book, state.get_workflow(self.con, self.wf_id), MockRunner())
        self.engine.run_until_halt()   # 第一轮:红牌 → waiting_approval

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def _wf(self):
        return state.get_workflow(self.con, self.wf_id)

    def test_red_card_halts_for_human(self):
        self.assertEqual(self._wf()["state"], "waiting_approval")
        ap = state.pending_approval(self.con, self.wf_id)
        self.assertIsNotNone(ap)
        self.assertIn("红牌", json.loads(ap["payload_json"])["reason"])

    def test_approve_reject_cycle_reaches_done(self):
        ap = state.pending_approval(self.con, self.wf_id)
        state.decide_approval(self.con, ap["id"], "rejected", "修红牌")
        BatchEngine(self.con, dict(self.con.execute(
            "SELECT * FROM books WHERE id=?", (self.book_id,)).fetchone()),
            self._wf(), MockRunner()).run_until_halt()
        self.assertEqual(self._wf()["state"], "done")   # 第2轮无红牌,均分8.6 ≥ 8.5 自动通过
        wf = self._wf()
        self.assertEqual(wf["loop_round"], 2)           # 走了两轮
        tasks = state.tasks_of(self.con, self.wf_id)
        roles = [t["role"] for t in tasks]
        self.assertEqual(roles.count("reader-m"), 4)    # 2读者 × 2轮
        self.assertEqual(roles.count("reviewer"), 2)
        self.assertGreater(state.batch_cost(self.con, self.wf_id), 0)
        pack = self.book_dir / "feedback-pack" / "b01" / "反馈汇总.json"
        self.assertTrue(pack.exists())
        packed = json.loads(pack.read_text(encoding="utf-8"))
        self.assertIn("conflicts", packed)              # 矛盾点检测(节奏快慢)
        commits = (self.book_dir / ".git").exists()
        self.assertTrue(commits)
        chapters = self.con.execute(
            "SELECT COUNT(*) c FROM chapters WHERE book_id=?", (self.book_id,)).fetchone()["c"]
        self.assertEqual(chapters, 4)

if __name__ == "__main__":
    unittest.main()

