# -*- coding: utf-8 -*-
"""M0 UI server:零第三方依赖,静态页面 + SQLite/JSON API。
启动:python -m orchestrator.server
"""
import json, pathlib, sqlite3, urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from orchestrator import state
from worker.runner import MockRunner
from worker.engine import BatchEngine

ROOT = pathlib.Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
DB = ROOT / "db" / "ui-demo.db"
NOVELS_ROOT = pathlib.Path(__import__("os").environ.get("NOVELS_ROOT", ROOT.parent))


def rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def read_text(path, limit=24000):
    try:
        return path.read_text(encoding="utf-8")[:limit]
    except Exception as e:
        return f"(无法读取:{e})"


def collect_files(book_dir):
    book_dir = pathlib.Path(book_dir)
    folders = ["正文章节", "读者反馈", "审稿反馈", "世界观", "角色档案", "大纲", "风格指南"]
    out = []
    for folder in folders:
        base = book_dir / folder
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file():
                rel = p.relative_to(book_dir).as_posix()
                out.append({"path": rel, "folder": folder,
                            "size": p.stat().st_size, "content": read_text(p)})
    for name in ["_创作进程.md", "_记忆文档.md", "全书简介.md", "作品信息.md", "拆书总纲.md"]:
        p = book_dir / name
        if p.exists():
            out.append({"path": name, "folder": "根目录", "size": p.stat().st_size,
                        "content": read_text(p)})
    return sorted(out, key=lambda x: x["path"])


def api_state():
    con = state.connect(DB); state.init_db(con)
    try:
        book = state.latest_book(con)
        if not book:
            return {"book": None, "workflow": None, "workflows": [], "tasks": [],
                    "events": [], "approval": None, "feedbacks": [], "chapters": [], "files": []}
        wf = con.execute("""SELECT * FROM workflows WHERE book_id=? 
                            ORDER BY (state='waiting_approval') DESC, id DESC LIMIT 1""",
                         (book["id"],)).fetchone()
        wf = dict(wf) if wf else None
        wf_id = wf["id"] if wf else 0
        workflows = rows(con, "SELECT * FROM workflows WHERE book_id=? ORDER BY id DESC LIMIT 12", (book["id"],))
        tasks = rows(con, "SELECT * FROM tasks WHERE workflow_id=? ORDER BY id", (wf_id,))
        events = rows(con, "SELECT * FROM task_events WHERE workflow_id=? ORDER BY id DESC LIMIT 80", (wf_id,))
        approval = state.latest_approval(con, wf_id)
        feedbacks = rows(con, """SELECT f.*, t.role, t.status FROM feedbacks f
                                  JOIN tasks t ON t.id=f.task_id
                                  WHERE t.workflow_id=? ORDER BY f.id DESC LIMIT 12""", (wf_id,))
        chapters = rows(con, """SELECT * FROM chapters WHERE book_id=? 
                                ORDER BY volume,number""", (book["id"],))
        cost = state.batch_cost(con, wf_id)
        if wf:
            wf["config"] = json.loads(wf["config_json"] or "{}")
            wf["cost_yuan"] = cost
        if approval:
            approval["payload"] = json.loads(approval["payload_json"] or "{}")
        for f in feedbacks:
            f["payload"] = json.loads(f["payload_json"] or "{}")
        return {"book": book, "workflow": wf, "workflows": workflows, "tasks": tasks,
                "events": events, "approval": approval, "feedbacks": feedbacks,
                "chapters": chapters, "files": collect_files(book["dir"])}
    finally:
        con.close()



def market_reports():
    """列出 novels 根目录下的市场风向报告(MVP 先直接读取 Markdown)。"""
    reports = []
    for p in sorted(NOVELS_ROOT.glob("番茄小说热点风向报告_*.md"), reverse=True):
        date = p.stem.rsplit("_", 1)[-1]
        reports.append({
            "id": p.stem,
            "title": f"番茄热点风向报告 · {date}",
            "date": date,
            "path": str(p),
            "size": p.stat().st_size if p.exists() else 0,
            "content": read_text(p),
        })
    return reports


def reset_demo():
    if DB.exists():
        DB.unlink()
    con = state.connect(DB); state.init_db(con); con.close()
    from scripts.seed_ui_demo import seed
    seed(DB)
    return api_state()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/state":
            return self.send_json(api_state())
        if path == "/api/market":
            return self.send_json({"reports": market_reports()})
        if path == "/api/demo/reset":
            return self.send_json(reset_demo())
        return super().do_GET()

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not path.startswith("/api/approvals/"):
            return self.send_json({"error": "not found"}, 404)
        parts = path.strip("/").split("/")
        if len(parts) != 4 or parts[3] != "decision":
            return self.send_json({"error": "not found"}, 404)
        try:
            n = int(parts[2])
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length) or b"{}")
            decision = payload.get("decision")
            if decision != "approved":
                raise ValueError("MVP 审批只支持 approved")
            con = state.connect(DB); state.init_db(con)
            try:
                state.decide_approval(con, n, decision, payload.get("note", ""))
                approval = state.latest_approval(con, n)
                book = con.execute("SELECT b.* FROM books b JOIN approvals a ON a.workflow_id=b.id WHERE a.id=?",
                                   (n,)).fetchone()
                wf = con.execute("SELECT * FROM workflows WHERE id=?", (approval["workflow_id"],)).fetchone()
                if book and wf:
                    engine = BatchEngine(con, dict(book), dict(wf), MockRunner())
                    engine.run_until_halt()
            finally:
                con.close()
            return self.send_json(api_state())
        except Exception as e:
            return self.send_json({"error": str(e)}, 400)

    def log_message(self, fmt, *args):
        print(" ", self.address_string(), fmt % args)


def main():
    DB.parent.mkdir(parents=True, exist_ok=True)
    if not DB.exists():
        reset_demo()
    server = ThreadingHTTPServer(("127.0.0.1", 8642), Handler)
    print("笔阵 UI:http://127.0.0.1:8642  (Ctrl+C 退出)")
    server.serve_forever()


if __name__ == "__main__":
    main()
