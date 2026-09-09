# -*- coding: utf-8 -*-
"""SQLite 是唯一事实来源:所有状态读写只经此模块。"""
import json, sqlite3, datetime, pathlib

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "db" / "schema.sql"

def connect(db_path):
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con

def init_db(con):
    con.executescript(SCHEMA.read_text(encoding="utf-8"))
    con.commit()

def now():
    return datetime.datetime.now().isoformat(timespec="seconds")

def create_book(con, title, dir_, target_words, config):
    cur = con.execute(
        "INSERT INTO books(title,dir,target_words,config_json) VALUES(?,?,?,?)",
        (title, str(dir_), target_words, json.dumps(config, ensure_ascii=False)))
    con.commit(); return cur.lastrowid

def latest_book(con):
    r = con.execute("SELECT * FROM books ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r) if r else None

def create_workflow(con, book_id, kind, volume, batch, config):
    cur = con.execute(
        "INSERT INTO workflows(book_id,kind,state,volume,batch,config_json) VALUES(?,?,?,?,?,?)",
        (book_id, kind, "idle", volume, batch, json.dumps(config, ensure_ascii=False)))
    con.commit(); return cur.lastrowid

def get_workflow(con, wf_id):
    return dict(con.execute("SELECT * FROM workflows WHERE id=?", (wf_id,)).fetchone())

def set_state(con, wf_id, st, loop_round=None):
    if loop_round is None:
        con.execute("UPDATE workflows SET state=?, updated_at=? WHERE id=?", (st, now(), wf_id))
    else:
        con.execute("UPDATE workflows SET state=?, loop_round=?, updated_at=? WHERE id=?",
                    (st, loop_round, now(), wf_id))
    con.commit()

def create_task(con, wf_id, role, spec):
    cur = con.execute("INSERT INTO tasks(workflow_id,role,spec) VALUES(?,?,?)", (wf_id, role, spec))
    con.commit(); return cur.lastrowid

def start_task(con, task_id, session_id):
    con.execute("UPDATE tasks SET status='running', session_id=?, started_at=? WHERE id=?",
                (session_id, now(), task_id))
    con.commit()

def finish_task(con, task_id, exit_code, tokens, cost, result_ref):
    con.execute("UPDATE tasks SET status='done', exit_code=?, tokens=?, cost_yuan=?, result_ref=?, finished_at=? WHERE id=?",
                (exit_code, tokens, cost, str(result_ref), now(), task_id))
    con.commit()

def add_event(con, wf_id, task_id, etype, payload):
    con.execute("INSERT INTO task_events(workflow_id,task_id,type,payload_json) VALUES(?,?,?,?)",
                (wf_id, task_id, etype, json.dumps(payload, ensure_ascii=False)))
    con.commit()

def add_feedback(con, task_id, role, score, risk, payload):
    con.execute("INSERT INTO feedbacks(task_id,reader_role,score,abandon_risk,payload_json) VALUES(?,?,?,?,?)",
                (task_id, role, score, risk, json.dumps(payload, ensure_ascii=False)))
    con.commit()

def add_review(con, task_id, verdict, red_cards, score):
    con.execute("INSERT INTO reviews(task_id,verdict,red_cards_json,score) VALUES(?,?,?,?)",
                (task_id, verdict, json.dumps(red_cards, ensure_ascii=False), score))
    con.commit()

def create_approval(con, wf_id, kind, payload):
    cur = con.execute("INSERT INTO approvals(workflow_id,kind,payload_json) VALUES(?,?,?)",
                      (wf_id, kind, json.dumps(payload, ensure_ascii=False)))
    con.commit(); return cur.lastrowid

def decide_approval(con, approval_id, decision, note=""):
    con.execute("UPDATE approvals SET decision=?, note=?, decided_at=? WHERE id=?",
                (decision, note, now(), approval_id))
    con.commit()

def pending_approval(con, wf_id):
    r = con.execute("SELECT * FROM approvals WHERE workflow_id=? AND decision='pending' ORDER BY id DESC",
                    (wf_id,)).fetchone()
    return dict(r) if r else None

def latest_approval(con, wf_id):
    r = con.execute("SELECT * FROM approvals WHERE workflow_id=? ORDER BY id DESC LIMIT 1",
                    (wf_id,)).fetchone()
    return dict(r) if r else None
def batch_cost(con, wf_id):
    r = con.execute("SELECT COALESCE(SUM(cost_yuan),0) s FROM tasks WHERE workflow_id=?", (wf_id,)).fetchone()
    return r["s"]

def upsert_chapter(con, book_id, volume, number, words, status, file):
    r = con.execute("SELECT id FROM chapters WHERE book_id=? AND volume=? AND number=?",
                    (book_id, volume, number)).fetchone()
    if r:
        con.execute("UPDATE chapters SET words=?, status=?, file=? WHERE id=?",
                    (words, status, str(file), r["id"]))
    else:
        con.execute("INSERT INTO chapters(book_id,volume,number,words,status,file) VALUES(?,?,?,?,?,?)",
                    (book_id, volume, number, words, status, str(file)))
    con.commit()

def events(con, wf_id, limit=50):
    rows = con.execute("SELECT * FROM task_events WHERE workflow_id=? ORDER BY id DESC LIMIT ?",
                       (wf_id, limit)).fetchall()
    return [dict(r) for r in rows]

def tasks_of(con, wf_id):
    rows = con.execute("SELECT * FROM tasks WHERE workflow_id=? ORDER BY id", (wf_id,)).fetchall()
    return [dict(r) for r in rows]

def book_words(con, book_id):
    r = con.execute("SELECT COALESCE(SUM(words),0) s FROM chapters WHERE book_id=?", (book_id,)).fetchone()
    return r["s"]

