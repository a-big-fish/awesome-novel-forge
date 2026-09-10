# -*- coding: utf-8 -*-
import unittest, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from worker.guards import evaluate

CFG = {"loop_max": 3, "budget_yuan": 15, "auto_pass_score": 8.5}

class TestGuards(unittest.TestCase):
    def test_budget_first(self):
        d = evaluate([], 9.0, 1, CFG, 16.0)
        self.assertEqual(d["action"], "human"); self.assertIn("成本", d["reason"])
    def test_red_card_drives_revision_even_if_score_high(self):
        d = evaluate([{"type": "continuity", "chapter": 3}], 9.0, 1, CFG, 5.0)
        self.assertEqual(d["action"], "revise"); self.assertIn("红牌", d["reason"])
        self.assertIn("第 2 轮", d["reason"])
    def test_round_max_forces_human(self):
        d = evaluate([], 7.0, 3, CFG, 5.0)
        self.assertEqual(d["action"], "human"); self.assertIn("轮数", d["reason"])
    def test_auto_pass(self):
        d = evaluate([], 8.6, 1, CFG, 5.0)
        self.assertEqual(d["action"], "auto_pass")
    def test_revise(self):
        d = evaluate([], 7.9, 1, CFG, 5.0)
        self.assertEqual(d["action"], "revise"); self.assertIn("第 2 轮", d["reason"])

if __name__ == "__main__":
    unittest.main()
