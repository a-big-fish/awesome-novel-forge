# -*- coding: utf-8 -*-
"""batch 工作流状态机(ARCHITECTURE.md §3.2 转移表的直接实现)。
M0 为同步逐步执行(mock runner 毫秒级);M1 换真 runner 后由 worker/__main__ 轮询驱动,
engine.step() 的接口不变。"""
import json, pathlib, re, subprocess
from orchestrator import state
from worker.merger import merge as merge_feedback
from .guards import evaluate

def _cjk(text):
    return sum(1 for c in text if "\u4e00" <= c <= "\u9fff")

def _chapter_label(chapters):
    return f"{min(chapters):02d}-{max(chapters):02d}章"

def _batch_label(volume, batch, chapters):
    return f"第{batch:02d}批_{_chapter_label(chapters)}"

def _payload_from_md(path):
    """读取 Markdown 中的结构化反馈块;兼容旧 JSON 文件。"""
    text = pathlib.Path(path).read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    m = re.search(r"```json\s*(.*?)\s*```", text, re.S)
    if not m:
        raise ValueError(f"反馈文件缺少 JSON 块: {path}")
    return json.loads(m.group(1))

def _chapter_counts(path, chapters):
    text = pathlib.Path(path).read_text(encoding="utf-8") if path.exists() else ""
    parts = re.split(r"(?m)^## 第(\d{2,})章\s*$", text)
    # re.split 返回 [前言, 章号, 正文, 章号, 正文...]
    sections = {int(parts[i]): parts[i + 1] for i in range(1, len(parts) - 1, 2)}
    return {ch: _cjk(sections.get(ch, "")) for ch in chapters}

class BatchEngine:
    def __init__(self, con, book, wf, runner):
        self.con, self.book, self.wf, self.runner = con, book, wf, runner
        self.book_dir = pathlib.Path(book["dir"])
        self.cfg = json.loads(book["config_json"])
        self.v = wf["volume"]; self.b = wf["batch"]
        self.manuscript_dir = self.book_dir / "正文章节" / f"第{self.v:02d}卷"

    # ---- 任务执行包装:事件 + 成本落库 ----
    def _run_task(self, role, spec, kind_label):
        tid = state.create_task(self.con, self.wf["id"], role, spec)
        state.add_event(self.con, self.wf["id"], tid, "task_started",
                        {"role": role, "kind": kind_label, "round": max(self.wf["loop_round"], 1)})
        state.start_task(self.con, tid, session_id=None)
        result = self.runner.run({"id": tid, "role": role, "spec": spec},
                                 {"book_dir": self.book_dir, "volume": self.v,
                                  "batch": self.b, "round": max(self.wf["loop_round"], 1), "chapters": wf_config_chapters(self.wf)})
        price = self.cfg["price_per_1k_tokens"].get(role, 0.01)
        cost = round(result["tokens"] / 1000 * price, 2)
        state.finish_task(self.con, tid, result["exit_code"], result["tokens"], cost, result["outputs"][0])
        state.add_event(self.con, self.wf["id"], tid, "task_finished",
                        {"role": role, "kind": kind_label, "cost": cost, "tokens": result["tokens"]})
        return tid, result

    def _fanout_readers(self):
        readers = self.cfg["readers"]
        for i in range(readers["male"]):
            self._run_task("reader-m", f"mock:reader-m{i+1}", "读者初读")
        for i in range(readers["female"]):
            self._run_task("reader-f", f"mock:reader-f{i+1}", "读者初读")
        tid, _ = self._run_task("reviewer", "mock:reviewer", "审稿")
        return tid

    def _collect_feedback(self, review_task_id):
        round_no = max(self.wf["loop_round"], 1)
        round_task_ids = {
            e["task_id"] for e in state.events(self.con, self.wf["id"], 200)
            if e["type"] == "task_started" and json.loads(e["payload_json"] or "{}").get("round") == round_no
        }
        feedbacks = []
        for t in state.tasks_of(self.con, self.wf["id"]):
            if t["role"].startswith("reader-") and t["status"] == "done" and t["id"] in round_task_ids:
                p = pathlib.Path(t["result_ref"])
                if p.exists():
                    payload = _payload_from_md(p)
                    state.add_feedback(self.con, t["id"], t["role"], payload["score"],
                                       payload["abandon_risk"], payload)
                    feedbacks.append({"role": t["role"], "score": payload["score"],
                                      "abandon_risk": payload["abandon_risk"], "payload": payload})
        rt = next(t for t in state.tasks_of(self.con, self.wf["id"]) if t["id"] == review_task_id)
        review = _payload_from_md(pathlib.Path(rt["result_ref"]))
        state.add_review(self.con, review_task_id, review["verdict"],
                         review["red_cards"], review.get("score"))
        packed = merge_feedback(feedbacks, review, self.book_dir / "审稿反馈",
                                _batch_label(self.v, self.b, wf_config_chapters(self.wf)))
        return packed, review

    def _archivist_commit(self, note):
        tid, _ = self._run_task("archivist", "mock:summary", "归档:摘要+_记忆文档版本")
        try:
            subprocess.run(["git", "add", "-A"], cwd=self.book_dir, check=True,
                           capture_output=True)
            r = subprocess.run(["git", "-c", "user.name=pen", "-c", "user.email=pen@local",
                                "commit", "-m", note], cwd=self.book_dir,
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            sha = r.stdout.strip()[:12] or "(no-change)"
            self.con.execute("INSERT INTO canon_versions(book_id,path,git_commit,note) VALUES(?,?,?,?)",
                             (self.book["id"], "_记忆文档.md", sha, note))
            self.con.commit()
            state.add_event(self.con, self.wf["id"], tid, "git_commit", {"sha": sha, "note": note})
        except Exception as e:  # git 不可用不阻塞流水线
            state.add_event(self.con, self.wf["id"], tid, "git_commit_failed", {"error": str(e)})

    def _evaluate_and_branch(self, review_task_id):
        packed, review = self._collect_feedback(review_task_id)
        cost = state.batch_cost(self.con, self.wf["id"])
        round_no = max(self.wf["loop_round"], 1)
        wf_cfg = json.loads(wf_config_chapters_raw(self.wf) or "{}")
        decision = evaluate(review["red_cards"], packed["avg"], round_no,
                            {"loop_max": wf_cfg.get("batch", {}).get("loop_max", self.cfg["batch"]["loop_max"]),
                             "budget_yuan": wf_cfg.get("batch", {}).get("budget_yuan", self.cfg["batch"]["budget_yuan"]),
                             "auto_pass_score": self.cfg["thresholds"]["auto_pass_score"]},
                            cost)
        state.add_event(self.con, self.wf["id"], None, "loop_decide",
                        {"action": decision["action"], "reason": decision["reason"],
                         "round": round_no, "avg": packed["avg"], "red_cards": len(review["red_cards"])})
        if decision["action"] == "auto_pass":
            self._archivist_commit(f"batch-{self.b:02d} 自动通过(轮{round_no})")
            state.set_state(self.con, self.wf["id"], "done")
        elif decision["action"] == "human":
            state.create_approval(self.con, self.wf["id"], "batch_review",
                                  {"reason": decision["reason"], "round": round_no,
                                   "red_cards": review["red_cards"], "avg": packed["avg"]})
            state.set_state(self.con, self.wf["id"], "waiting_approval")
        else:
            state.set_state(self.con, self.wf["id"], "revision", loop_round=round_no + 1)

    # ---- 状态转移(§3.2 表) ----
    def step(self):
        wf = state.get_workflow(self.con, self.wf["id"])
        self.wf = wf
        st = wf["state"]
        if st == "idle":
            chapters = wf_config_chapters(wf)
            spec = "mock:draft"
            state.add_event(self.con, wf["id"], None, "batch_start",
                            {"volume": self.v, "batch": self.b, "chapters": chapters})
            self._run_task("author", spec, f"写作第 {chapters[0]}–{chapters[-1]} 章草稿")
            f = self.manuscript_dir / f"{_chapter_label(chapters)}.md"
            counts = _chapter_counts(f, chapters)
            for ch in chapters:
                state.upsert_chapter(self.con, self.book["id"], self.v, ch,
                                     counts.get(ch, 0), "draft", f)
            state.set_state(self.con, wf["id"], "drafting")
            self.wf = state.get_workflow(self.con, wf["id"])
            self.step()  # drafting → feedback(批内连续执行)
        elif st == "drafting":
            state.add_event(self.con, wf["id"], None, "phase",
                            {"phase": "feedback", "round": max(wf["loop_round"], 1)})
            self._fanout_readers()
            state.set_state(self.con, wf["id"], "feedback")
        elif st == "feedback":
            review_tid = max(t["id"] for t in state.tasks_of(self.con, wf["id"])
                             if t["role"] == "reviewer")
            self._evaluate_and_branch(review_tid)
        elif st == "revision":
            chapters = wf_config_chapters(wf)
            state.add_event(self.con, wf["id"], None, "phase",
                            {"phase": "revision", "round": wf["loop_round"]})
            feedback_pack = self.book_dir / "审稿反馈" / f"{_batch_label(self.v, self.b, chapters)}反馈汇总.md"
            self._run_task("author", "mock:revise",
                           f"按 {feedback_pack.name} 修订第 {chapters[0]}–{chapters[-1]} 章(轮 {wf['loop_round']})")
            f = self.manuscript_dir / f"{_chapter_label(chapters)}.md"
            counts = _chapter_counts(f, chapters)
            for ch in chapters:
                if f.exists():
                    state.upsert_chapter(self.con, self.book["id"], self.v, ch,
                                         counts.get(ch, 0), "revised", f)
            state.set_state(self.con, wf["id"], "drafting")  # 修订后重走反馈
            self.step()
        elif st == "waiting_approval":
            ap = state.latest_approval(self.con, wf["id"])
            if ap and ap["decision"] == "approved":
                self._archivist_commit(f"batch-{self.b:02d} 人工通过")
                state.set_state(self.con, wf["id"], "done")
                state.add_event(self.con, wf["id"], None, "batch_done", {})
            # pending → no-op,等人工
        elif st == "done":
            pass

    def run_until_halt(self, max_steps=50):
        for _ in range(max_steps):
            wf = state.get_workflow(self.con, self.wf["id"])
            if wf["state"] == "done":
                return wf["state"]
            if wf["state"] == "waiting_approval":
                ap = state.latest_approval(self.con, wf["id"])
                # 人工已决策时继续消费;未决策才是真正的暂停点。
                if ap is None or ap["decision"] == "pending":
                    return wf["state"]
            self.step()
        raise RuntimeError("超过 max_steps 仍未停机,检查状态机")

def wf_config_chapters_raw(wf):
    return wf.get("config_json") or "{}"

def wf_config_chapters(wf):
    cfg = json.loads(wf_config_chapters_raw(wf) or "{}")
    ch = cfg.get("chapters", [1, 2, 3, 4])
    return ch








