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

def _batch_label(ctx):
    chapters = ctx["chapters"]
    first, last = min(chapters), max(chapters)
    return f"第{ctx['batch']:02d}批_{first:02d}-{last:02d}章"

def _reader_label(kind):
    _, no = kind.rsplit("-", 1)
    return ("男读者" if no.startswith("m") else "女读者") + no.lstrip("mf")

def _json_markdown(title, payload):
    import json
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    return f"# {title}\n\n```json\n{body}\n```\n"

class MockRunner(BaseRunner):
    """假 Agent:按 spec 从 fixtures 拷贝预生成产物,模拟耗时与 token 成本。
    spec 形如 mock:draft | mock:revise | mock:summary | mock:reader-m1 | mock:reviewer """
    def run(self, task, ctx):
        time.sleep(0.15)  # 模拟 Agent 耗时,让事件时间线可读
        kind = task["spec"].split(":", 1)[1]
        role = task["role"]
        v, b, rnd = ctx["volume"], ctx["batch"], ctx["round"]
        vdir = ctx["book_dir"] / "正文章节" / f"第{v:02d}卷"
        rdir = ctx["book_dir"] / "读者反馈"
        label = _batch_label(ctx)
        tokens = {"author": 92000, "reader-m": 45000, "reader-f": 45000,
                  "reviewer": 60000, "archivist": 10000}.get(role, 30000)

        if kind in ("draft", "revise"):
            vdir.mkdir(parents=True, exist_ok=True)
            src_dir = "drafts" if kind == "draft" else "round2"
            outputs = []
            for ch in ctx["chapters"]:
                src = FIXTURES / "b01" / src_dir / (f"ch{ch:02d}.md" if kind == "draft" else f"ch{ch:02d}_修订稿.md")
                dst = vdir / f"第{ch:02d}章.md"
                dst.write_text(f"## 第{ch:02d}章\n\n" + src.read_text(encoding="utf-8").strip() + "\n", encoding="utf-8")
                outputs.append(dst)
            return {"exit_code": 0, "session_id": f"mock-s-{task['id']}",
                    "tokens": tokens, "outputs": outputs}

        if kind.startswith("reader"):
            _, no = kind.rsplit("-", 1)
            rdir = rdir / ("男读者" if no.startswith("m") else "女读者")
            rdir.mkdir(parents=True, exist_ok=True)
            src = FIXTURES / "b01" / f"round{rnd}" / f"{kind}.json"
            payload = json.loads(src.read_text(encoding="utf-8"))
            dst = rdir / f"{label}阅读体验_{_reader_label(kind)}.md"
            dst.write_text(_json_markdown(f"{label}阅读体验 · {_reader_label(kind)}", payload), encoding="utf-8")
            return {"exit_code": 0, "session_id": f"mock-s-{task['id']}",
                    "tokens": tokens, "outputs": [dst]}

        if kind == "reviewer":
            vdir = ctx["book_dir"] / "审稿反馈"
            vdir.mkdir(parents=True, exist_ok=True)
            src = FIXTURES / "b01" / f"round{rnd}" / "reviewer.json"
            payload = json.loads(src.read_text(encoding="utf-8"))
            dst = vdir / f"{label}审稿意见.md"
            dst.write_text(_json_markdown(f"第{b:02d}批 · {label.split('_', 1)[1]}审稿意见", payload), encoding="utf-8")
            return {"exit_code": 0, "session_id": f"mock-s-{task['id']}",
                    "tokens": tokens, "outputs": [dst]}

        if kind == "summary":
            dst = ctx["book_dir"] / "_记忆文档.md"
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
