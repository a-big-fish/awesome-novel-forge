# -*- coding: utf-8 -*-
"""Agent 执行器接口。M0 用 MockRunner(读 fixtures);M0.5 起用 CodexRunner 真调 codex exec。
两者对 engine 完全同接口:run(task, ctx) -> dict(exit_code, session_id, tokens, result_ref)
"""
import json, pathlib, shutil, time, random

FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures"
PRICE = json.loads((FIXTURES.parent / "defaults.json").read_text(encoding="utf-8"))["price_per_1k_tokens"]

class BaseRunner:
    def run(self, task, ctx):
        raise NotImplementedError

def _cjk_count(text):
    return sum(1 for c in text if "\u4e00" <= c <= "\u9fff")

class MockRunner(BaseRunner):
    """假 Agent:按 spec 从 fixtures 拷贝预生成产物,模拟耗时与 token 成本。
    spec 形如 mock:draft | mock:revise | mock:summary | mock:reader-m1 | mock:reviewer """
    def run(self, task, ctx):
        time.sleep(0.15)  # 模拟 Agent 耗时,让事件时间线可读
        kind = task["spec"].split(":", 1)[1]
        role = task["role"]
        v, b, rnd = ctx["volume"], ctx["batch"], ctx["round"]
        vdir = ctx["book_dir"] / "manuscripts" / f"v{v:02d}" / f"b{b:02d}"
        rdir = ctx["book_dir"] / "reviews" / f"b{b:02d}"
        tokens = {"author": 92000, "reader-m": 45000, "reader-f": 45000,
                  "reviewer": 60000, "archivist": 10000}.get(role, 30000)

        if kind == "draft":
            vdir.mkdir(parents=True, exist_ok=True)
            outs = []
            for ch in ctx["chapters"]:
                src = FIXTURES / "b01" / "drafts" / f"ch{ch:02d}.md"
                dst = vdir / f"ch{ch:02d}_草稿.md"
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                outs.append(dst)
            return {"exit_code": 0, "session_id": f"mock-s-{task['id']}-{random.randint(100,999)}",
                    "tokens": tokens, "outputs": outs}

        if kind == "revise":
            vdir.mkdir(parents=True, exist_ok=True)
            outs = []
            for ch in ctx["chapters"]:
                src = FIXTURES / "b01" / "round2" / f"ch{ch:02d}_修订稿.md"
                dst = vdir / f"ch{ch:02d}_修订稿.md"
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                outs.append(dst)
            return {"exit_code": 0, "session_id": f"mock-s-{task['id']}",
                    "tokens": tokens, "outputs": outs}

        if kind.startswith("reader"):
            rdir.mkdir(parents=True, exist_ok=True)
            src = FIXTURES / "b01" / f"round{rnd}" / f"{kind}.json"
            dst = rdir / f"round{rnd}" / f"{kind}.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            return {"exit_code": 0, "session_id": f"mock-s-{task['id']}",
                    "tokens": tokens, "outputs": [dst]}

        if kind == "reviewer":
            rdir.mkdir(parents=True, exist_ok=True)
            src = FIXTURES / "b01" / f"round{rnd}" / "reviewer.json"
            dst = rdir / f"round{rnd}" / "reviewer.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            return {"exit_code": 0, "session_id": f"mock-s-{task['id']}",
                    "tokens": tokens, "outputs": [dst]}

        if kind == "summary":
            sdir = ctx["book_dir"] / "canon" / "summaries"
            sdir.mkdir(parents=True, exist_ok=True)
            dst = sdir / f"b{b:02d}.md"
            shutil.copyfile(FIXTURES / "b01" / "summary_b01.md", dst)
            return {"exit_code": 0, "session_id": f"mock-s-{task['id']}",
                    "tokens": tokens, "outputs": [dst]}

        raise ValueError(f"未知 mock spec: {task['spec']}")

class CodexRunner(BaseRunner):
    """M0.5 接入:codex exec --json --output-last-message -C <workdir> --sandbox <role>
    逐行解析 JSONL 落 task_events,提取 session_id 回写,token×单价算成本。
    M0 阶段不启用,先以 MockRunner 打通全链路。"""
    def run(self, task, ctx):
        raise NotImplementedError("M0.5 接入真实 codex exec;接口与 MockRunner 一致")


