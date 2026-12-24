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
                                           {"chapters": [1, 2, 3, 4], "batch": {"loop_max": 2}})
        self.engine = BatchEngine(self.con, book, state.get_workflow(self.con, self.wf_id), MockRunner())
        self.engine.run_until_halt()   # 第1轮红牌自动返修,第2轮到上限 → waiting_approval

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def _wf(self):
        return state.get_workflow(self.con, self.wf_id)

    def test_red_card_revises_then_loop_max_halts_for_human(self):
        first = [e for e in state.events(self.con, self.wf_id, 20) if e["type"] == "loop_decide" and json.loads(e["payload_json"]).get("round") == 1][0]
        self.assertEqual(json.loads(first["payload_json"])["action"], "revise")
        self.assertEqual(self._wf()["state"], "waiting_approval")
        ap = state.pending_approval(self.con, self.wf_id)
        self.assertIsNotNone(ap)
        self.assertIn("轮数", json.loads(ap["payload_json"])["reason"])

    def test_unsupported_reject_halts_instead_of_spinning(self):
        """MVP 只确认不驳回:rejected 应停在人工门,不能空转到 max_steps 报错。"""
        ap = state.pending_approval(self.con, self.wf_id)
        state.decide_approval(self.con, ap["id"], "rejected", "不支持驳回")
        st = BatchEngine(self.con, dict(self.con.execute(
            "SELECT * FROM books WHERE id=?", (self.book_id,)).fetchone()),
            self._wf(), MockRunner()).run_until_halt(max_steps=5)
        self.assertEqual(st, "waiting_approval")
        self.assertEqual(self._wf()["state"], "waiting_approval")

    def test_approve_confirms_batch_and_reaches_done(self):
        ap = state.pending_approval(self.con, self.wf_id)
        state.decide_approval(self.con, ap["id"], "approved", "确认本批")
        BatchEngine(self.con, dict(self.con.execute(
            "SELECT * FROM books WHERE id=?", (self.book_id,)).fetchone()),
            self._wf(), MockRunner()).run_until_halt()
        self.assertEqual(self._wf()["state"], "done")   # 人工确认后归档
        wf = self._wf()
        self.assertEqual(wf["loop_round"], 2)           # 走了两轮
        tasks = state.tasks_of(self.con, self.wf_id)
        roles = [t["role"] for t in tasks]
        self.assertEqual(roles.count("reader-m"), 4)    # 2读者 × 2轮
        self.assertEqual(roles.count("reviewer"), 2)
        self.assertGreater(state.batch_cost(self.con, self.wf_id), 0)
        pack = self.book_dir / "审稿反馈" / "第01批_01-04章反馈汇总.md"
        self.assertTrue(pack.exists())
        self.assertIn("```json", pack.read_text(encoding="utf-8"))
        commits = (self.book_dir / ".git").exists()
        self.assertTrue(commits)
        for name in ["_创作进程.md", "_记忆文档.md", "全书简介.md", "作品信息.md", "拆书总纲.md"]:
            self.assertTrue((self.book_dir / name).exists(), name)
        for ch in [1, 2, 3, 4]:
            self.assertTrue((self.book_dir / "正文章节" / "第01卷" / f"第{ch:02d}章.md").exists())
        self.assertTrue((self.book_dir / "读者反馈" / "男读者" / "第01批_01-04章阅读体验_男读者1.md").exists())
        self.assertTrue((self.book_dir / "读者反馈" / "女读者" / "第01批_01-04章阅读体验_女读者1.md").exists())
        self.assertTrue((self.book_dir / "审稿反馈" / "第01批_01-04章审稿意见.md").exists())
        self.assertFalse((self.book_dir / "读者反馈" / "第01批_01-04章阅读体验_男读者1.md").exists())
        self.assertFalse((self.book_dir / "读者反馈" / "第01批_01-04章审稿意见.md").exists())
        chapters = self.con.execute(
            "SELECT COUNT(*) c FROM chapters WHERE book_id=?", (self.book_id,)).fetchone()["c"]
        self.assertEqual(chapters, 4)

if __name__ == "__main__":
    unittest.main()

