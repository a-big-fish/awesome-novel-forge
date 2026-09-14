# -*- coding: utf-8 -*-
"""M0 UI server:零第三方依赖,静态页面 + SQLite/JSON API。
启动:python -m orchestrator.server
"""
import datetime
import json
import os
import pathlib
import re
import sqlite3
import threading
import time
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from orchestrator import state
from worker.runner import MockRunner
from worker.engine import BatchEngine
from worker.market_runner import MarketRunner, MockMarketRunner

ROOT = pathlib.Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
DB = ROOT / "db" / "ui-demo.db"
NOVELS_ROOT = pathlib.Path(os.environ.get("NOVELS_ROOT", ROOT.parent))
MARKET_REPORT_DIR = pathlib.Path(os.environ.get("MARKET_REPORT_DIR", NOVELS_ROOT / "风向报告"))
MARKET_PROMPT_FILE = pathlib.Path(os.environ.get("MARKET_PROMPT_FILE", ROOT / "prompt" / "_template" / "market_researcher.md"))
market_lock = threading.Lock()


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
    """列出旧版根目录与新版风向报告目录中的报告，按日期倒序。"""
    paths = list(NOVELS_ROOT.glob("番茄小说热点风向报告_*.md"))
    MARKET_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    paths.extend(MARKET_REPORT_DIR.glob("番茄小说热点风向报告_*.md"))
    selected = {}
    for p in paths:
        match = re.search(r"(\d{4}-\d{2})", p.stem)
        date = match.group(1) if match else "未知"
        # 新版目录优先，旧版根目录同名/同日期文件只作为迁移前兼容。
        if date not in selected or p.parent == MARKET_REPORT_DIR:
            selected[date] = p
    reports = []
    for date, p in selected.items():
        reports.append({
            "id": str(p.resolve()),
            "title": f"番茄热点风向报告 · {date}",
            "date": date,
            "path": str(p),
            "size": p.stat().st_size if p.exists() else 0,
            "content": read_text(p),
        })
    return sorted(reports, key=lambda item: (item["date"], item["path"]), reverse=True)


def ensure_market_job_columns(con):
    """兼容 2026-09 之前的 market_jobs 表，补齐实时状态列。"""
    columns = {r["name"] for r in con.execute("PRAGMA table_info(market_jobs)")}
    if "activity" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN activity TEXT DEFAULT ''")
    if "log_path" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN log_path TEXT")
    if "updated_at" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN updated_at TEXT")
    if "pid" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN pid INTEGER")
    if "events_json" not in columns:
        con.execute("ALTER TABLE market_jobs ADD COLUMN events_json TEXT DEFAULT '[]'")
    con.commit()


def market_jobs():
    con = state.connect(DB); state.init_db(con)
    try:
        ensure_market_job_columns(con)
        jobs = rows(con, "SELECT * FROM market_jobs ORDER BY id DESC LIMIT 20")
        for job in jobs:
            try:
                events = json.loads(job.pop("events_json") or "[]")
            except Exception:
                events = []
            job["events"] = events[-8:][::-1]
        return jobs
    finally:
        con.close()


def _run_market_job(job_id, requested_date):
    runner = MockMarketRunner() if os.environ.get("MARKET_RUNNER", "").lower() == "mock" else MarketRunner(
        prompt_path=MARKET_PROMPT_FILE, report_dir=MARKET_REPORT_DIR)
    log_path = MARKET_REPORT_DIR / ".logs" / f"market-job-{job_id}.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    job = {"id": job_id, "date": requested_date, "log_path": str(log_path)}

    job_events = []

    def on_event(activity, source="orchestrator", raw=None):
        event = {"ts": state.now(), "source": source, "text": str(activity)[:500]}
        if raw:
            event["raw"] = str(raw)[:1000]
        job_events.append(event)
        con = state.connect(DB); state.init_db(con)
        try:
            ensure_market_job_columns(con)
            con.execute("UPDATE market_jobs SET activity=?, log_path=?, events_json=?, updated_at=? WHERE id=?",
                        (event["text"], str(log_path), json.dumps(job_events[-50:], ensure_ascii=False), state.now(), job_id))
            con.commit()
        finally:
            con.close()

    try:
        con = state.connect(DB); state.init_db(con)
        try:
            ensure_market_job_columns(con)
            con.execute("""UPDATE market_jobs
                           SET status='running', activity=?, log_path=?, events_json=?, updated_at=?
                           WHERE id=?""",
                        ("启动 codex exec", str(log_path), json.dumps(job_events[-50:], ensure_ascii=False), state.now(), job_id)); con.commit()
        finally:
            con.close()

        started_at = time.monotonic()
        last_event_at = [time.monotonic()]
        stop_heartbeat = threading.Event()

        def event_touch(*args, **kwargs):
            last_event_at[0] = time.monotonic()
            return on_event(*args, **kwargs)

        def emit_heartbeat():
            # Codex 网页搜索/推理可能长期没有 JSONL 事件，心跳用于确认进程仍活着。
            while not stop_heartbeat.wait(10):
                if last_event_at[0] < time.monotonic() - 5:
                    event_touch(f"运行中 {int(time.monotonic() - started_at)} 秒；等待 Codex 新事件")

        heartbeat = threading.Thread(target=emit_heartbeat, daemon=True, name=f"market-heartbeat-{job_id}")
        heartbeat.start()
        try:
            result = runner.run(job, event_touch)
        finally:
            stop_heartbeat.set()
        report_path = result.get("report_path", "")
        tokens = int(result.get("tokens", 0))
        session_id = result.get("session_id", "")
        final_log_path = result.get("log_path", str(log_path))
        activity = "报告生成完成并已通过结构校验"
        con = state.connect(DB); state.init_db(con)
        try:
            ensure_market_job_columns(con)
            con.execute("""UPDATE market_jobs
                           SET status='done', report_path=?, session_id=?, tokens=?,
                               activity=?, log_path=?, events_json=?, updated_at=?, finished_at=?
                           WHERE id=?""",
                        (report_path, session_id, tokens, activity, final_log_path,
                         json.dumps(job_events[-50:], ensure_ascii=False), state.now(), state.now(), job_id)); con.commit()
        finally:
            con.close()
    except Exception as exc:
        con = state.connect(DB); state.init_db(con)
        try:
            ensure_market_job_columns(con)
            con.execute("""UPDATE market_jobs
                           SET status='failed', error=?, activity=?, log_path=?, events_json=?, updated_at=?, finished_at=?
                           WHERE id=?""",
                        (str(exc), f"失败:{str(exc)[-300:]}", str(log_path),
                         json.dumps(job_events[-50:], ensure_ascii=False), state.now(), state.now(), job_id)); con.commit()
        finally:
            con.close()


def create_market_job(requested_date=None):
    date_text = requested_date or datetime.date.today().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-\d{2}", date_text):
        raise ValueError("日期格式应为 YYYY-MM")
    con = state.connect(DB); state.init_db(con)
    try:
        ensure_market_job_columns(con)
        running = con.execute("SELECT COUNT(*) n FROM market_jobs WHERE status IN ('queued','running')").fetchone()["n"]
        if running:
            raise RuntimeError("已有市场风向任务在运行")
        cur = con.execute("INSERT INTO market_jobs(status) VALUES('queued')")
        job_id = cur.lastrowid
        con.commit()
    finally:
        con.close()
    thread = threading.Thread(target=_run_market_job, args=(job_id, date_text), daemon=True, name=f"market-job-{job_id}")
    thread.start()
    return job_id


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
            return self.send_json({"reports": market_reports(), "jobs": market_jobs()})
        if path == "/api/demo/reset":
            return self.send_json(reset_demo())
        return super().do_GET()

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/market/generate":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                with market_lock:
                    job_id = create_market_job(payload.get("date"))
                return self.send_json({"ok": True, "job_id": job_id})
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 400)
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
