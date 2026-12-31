"""Guest 接口投影。一个数据库绑定一张书桌，成员共用书稿，单独记录操作。"""

import json
import re
import time

from .errors import ConflictError, NotFoundError, ValidationError
from .remote_access import (
    WRITE,
    document_path,
    export_zip,
    inspect_tree,
    manuscript,
    require,
)
from .remote_jobs import ACTIVE, POLICY, source_version
from .remote_opening import edit_field, read_opening, save_opening, sync_opening
from .remote_progress import progress
from .store import new_id, now, payload_digest


def fields(row, keys):
    return {key: row[key] for key in keys.split() if key in row} if row else None


def proposal(row):
    if row:
        return {**fields(row, "id version status"), **fields(row["payload"], "idea draft answers")}
    return None


def run_info(row):
    questions = (row.get("envelope") or {}).get("questions", [])
    return {
        **fields(row, "id status mode target_chapters proposal_id created_at"),
        "questions": [fields(q, "text options") for q in questions],
        "resumable": bool(row["session_id"]),
    }


def job_info(row):
    return fields(row, "id operation state proposal_id approval created latency_ms usage")


def current(condition):
    if not condition:
        raise ConflictError("版本或任务状态已变化")


def bundle(book, run, job):
    current(run["status"] in ("awaiting_review", "approved") and job["state"] == "done")
    version, files = manuscript(book)
    current(version == job["output_digest"])
    chosen, chapters = [], []
    for path, data in files.items():
        text = data.decode("utf-8-sig")
        if run["mode"] == "planning":
            if path.startswith("正文/"):
                continue
        else:
            if not path.startswith("正文/"):
                continue
            first = next((line.strip() for line in text.splitlines() if line.strip()), "")
            match = re.match(r"^#\s+第\s*(\d+)\s*章", first) or re.match(
                r"第\s*(\d+)\s*章", path.split("/")[-1]
            )
            if not match or int(match[1]) not in run["target_chapters"]:
                continue
            chapters.append(int(match[1]))
        chosen.append({"path": path, "content": text})
    current(chosen and sorted(chapters) == sorted(run["target_chapters"]))
    return {"version": version, "files": chosen}


class GuestAPI:
    def __init__(self, jobs):
        self.jobs = jobs
        self.store = jobs.store
        self.policy = jobs.policy
        self.last_export = 0.0
        self.details = {}
        for book in self.store.list_books():
            directory = self.policy.ensure_existing_book(book["directory"])
            if not (directory / "开书信息.json").exists() and not self.busy(book["id"]):
                sync_opening(jobs, book, jobs.proposals.latest(book["id"]))

    def books(self):
        return [fields(b, "id title") for b in self.store.list_books()]

    def book(self, book_id):
        book = self.store.get_book(book_id)
        path = self.policy.ensure_existing_book(book["directory"])
        require(path.name == book_id and not book["publish_enabled"])
        return book, path

    def metrics(self):
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT count(*) tasks,count(approval) checks,coalesce(sum(usage),0) approval_tokens,"
                "coalesce(sum(state IN ('checking','running','saving','cancelling')),0) running,coalesce(sum(state='waiting'),0) waiting,"
                "coalesce(sum(state='unknown'),0) unresolved FROM guest_jobs"
            ).fetchone()
            stats = db.execute(
                "SELECT approval,count(*),avg(latency_ms) FROM guest_jobs WHERE approval IS NOT NULL "
                "GROUP BY approval"
            ).fetchall()
            perf = db.execute(
                "SELECT count(*) samples,avg(elapsed_ms) elapsed_ms,avg(first_event_ms) first_event_ms,"
                "coalesce(sum(tokens),0) tokens FROM guest_progress"
            ).fetchone()
        return {
            **dict(row),
            **dict(perf),
            "decisions": {s[0]: {"count": s[1], "avg_ms": round(s[2] or 0)} for s in stats},
        }

    def read(self, route, ref, query, subject):
        q = self.jobs
        if route == "overview":
            return {"books": self.books()}
        if route == "metrics":
            return self.metrics()
        if route == "health":
            return {"ok": True}
        if route == "capabilities":
            return {"role": "guest", "features": ["writing", "documents", "export"]}
        if route == "error-catalog":
            return {"entries": []}
        if route == "proposals/:":
            item = q.proposals.get(ref)
            self.book(item["book_id"])
            return proposal(item)
        if route == "proposal-jobs/:":
            job = q.job(ref)
            require(ref.startswith("job-"))
            self.book(job["book_id"])
            return job_info(job)
        if route.startswith("writing-runs/"):
            run = q.writing.get(ref)
            _, directory = self.book(run["book_id"])
            if route == "writing-runs/:":
                return run_info(run)
            latest = q.proposals.latest(run["book_id"])
            current(latest and latest["id"] == run["proposal_id"] and latest["status"] == "confirmed")
            current(not self.busy(run["book_id"]))
            return bundle(directory, run, q.job(ref))
        book, directory = self.book(ref)
        job = q.latest(ref)
        busy = bool(job and job["state"] in ACTIVE)
        if route == "books/:/progress":
            return {"job": job_info(job), "busy": busy, "console": progress(q, job), "metrics": self.metrics()}
        if route == "books/:":
            # 仅缓存鉴权后的短期展示数据。审批、编辑、审阅和导出仍重新核对文件。
            stamp = (job["id"], job["state"]) if job else None
            cached = self.details.get(ref)
            if not busy and cached and cached[0] == stamp and cached[1] > time.monotonic():
                return cached[2]
            latest = q.proposals.latest(ref)
            detail = {
                "book": fields(book, "id title"),
                "latest_proposal": proposal(latest),
                "opening": read_opening(self.store, ref, latest),
                "writing_runs": [run_info(r) for r in q.writing.list_for_book(ref)],
                "job": job_info(job),
                "console": progress(q, job),
                "busy": busy,
                "documents": [],
            }
            if not busy:
                digest, files = manuscript(directory)
                detail.update(version=digest, files=len(files), documents=q.documents.list_documents(ref))
                for run in detail["writing_runs"]:
                    if run["status"] in ("awaiting_review", "approved"):
                        run["stale"] = q.job(run["id"])["output_digest"] != digest
                if len(self.details) >= 12:
                    self.details.pop(next(iter(self.details)))
                self.details[ref] = (stamp, time.monotonic() + 6, detail)
            return detail
        current(not busy)
        if route == "books/:/export":
            current(not self.last_export or time.monotonic() - self.last_export >= 3)
            self.last_export = time.monotonic()
            digest, files = manuscript(directory)
            data, result = b"", "failed"
            try:
                data = export_zip(directory, query["version"], q.tmp)
                result = "prepared"
                return data
            finally:
                with self.store.transaction() as db:
                    timestamp = now()
                    db.execute(
                        "INSERT INTO guest_exports VALUES(?,?,?,?,?,?)",
                        (ref, digest, len(files), len(data), result, timestamp),
                    )
                    db.execute(
                        "INSERT INTO guest_activity(actor,operation,resource,created) VALUES(?,?,?,?)",
                        (subject, route, ref, timestamp),
                    )
        inspect_tree(directory)
        if route == "books/:/documents":
            return q.documents.list_documents(ref)
        path = document_path(query["path"])
        if route.endswith("/content"):
            return q.documents.get_document(ref, path)
        if route.endswith("/history"):
            return [fields(row, "id version created_at") for row in q.documents.history(ref, path)]
        if route.endswith("/diff"):
            return q.documents.diff(ref, path, int(query["from"]), int(query["to"]))
        raise NotFoundError("未知接口")

    def busy(self, book_id):
        job = self.jobs.latest(book_id)
        return bool(job and job["state"] in ACTIVE)

    def write(self, route, ref, body, key, expires, subject):
        require(isinstance(body, dict))
        if route == "books" and "idea" in body:
            require(
                set(body) == {"title", "idea"} and isinstance(body["idea"], str) and len(body["idea"]) <= 20000
            )
        else:
            require(set(body) == set(WRITE[route].split()))
        for name, value in body.items():
            if name == "count":
                require(type(value) is int and 1 <= value <= 3)
            elif name == "answers":
                require(isinstance(value, list) and (0 if route == "books/:/opening" else 1) <= len(value) <= 8)
            elif name == "accept_recommended":
                require(type(value) is bool)
            else:
                require(isinstance(value, str))
        identity = self.jobs.identity
        # 保留旧单人库的请求键，避免升级后重放已有操作。
        scope = [identity.owner, subject] if identity.membership.shared else [identity.owner]
        request_id = payload_digest([*scope, key])
        digest = payload_digest([route, ref, body])
        with self.store.transaction(immediate=True) as db:
            prior = db.execute("SELECT * FROM guest_requests WHERE id=?", (request_id,)).fetchone()
            if prior:
                current(prior["digest"] == digest and prior["response"] is not None)
                return prior["status"], json.loads(prior["response"])
            db.execute("INSERT INTO guest_requests(id,digest) VALUES(?,?)", (request_id, digest))
            db.execute(
                "INSERT INTO guest_activity(actor,operation,resource,request_id,created) VALUES(?,?,?,?,?)",
                (subject, route, ref, request_id, now()),
            )
        status, response = self.dispatch(route, ref, body, request_id, expires, subject)
        with self.store.transaction() as db:
            db.execute(
                "UPDATE guest_requests SET status=?,response=? WHERE id=?",
                (status, json.dumps(response, ensure_ascii=False), request_id),
            )
        return status, response

    def dispatch(self, route, ref, body, key, expires, subject):
        q = self.jobs
        writer = q.writing
        if route == "books":
            title = body["title"].strip()
            if not 1 <= len(title) <= 100:
                raise ValidationError("书名无效")
            identifier = new_id("book")
            directory = self.policy.books / identifier
            require(self.policy.books.resolve() == self.policy.books)
            directory.mkdir()
            self.policy.ensure_existing_book(directory)
            result = self.store.create_book(
                title=title, directory=directory, publish_enabled=False, book_id=identifier
            )
            save_opening(
                q,
                result,
                None,
                {"proposal_id": "", "idea": body.get("idea", ""), "answers": [], "instruction": ""},
            )
            return 201, fields(result, "id title")
        if route == "proposal-jobs/:/cancel":
            require(ref.startswith("job-"))
            self.book(q.job(ref)["book_id"])
            return 200, job_info(q.cancel(ref))
        run = None
        if route.startswith("writing-runs/"):
            run = writer.get(ref)
            book_id = run["book_id"]
        elif route.startswith("proposals/"):
            book_id = q.proposals.get(ref)["book_id"]
        else:
            book_id = ref
        book, directory = self.book(book_id)
        self.details.pop(book_id, None)
        if route == "writing-runs/:/cancel":
            if ref in q.events:
                return 200, job_info(q.cancel(ref))
            return 200, run_info(writer.cancel(ref))
        current(not self.busy(book_id))
        if route == "books/:/opening":
            return 200, save_opening(q, book, q.proposals.latest(book_id), body)
        inspect_tree(directory)
        queued = [r["id"] for r in writer.list_for_book(book_id) if r["status"] in ("queued", "running")]
        current(not queued or (route.endswith("/execute") and queued == [ref]))
        if "/documents/" in route:
            return 200, self.edit(book_id, route, body, key)
        latest = q.proposals.latest(book_id)
        if route in ("books/:/proposals", "books/:/proposals/revise"):
            revise = route.endswith("/revise")
            draft = read_opening(self.store, book_id, latest)
            draft.pop("updated", None)
            if revise:
                current(latest and latest["id"] == body["proposal_id"])
                draft["instruction"] = body["instruction"]
            else:
                current(not latest)
                draft["idea"] = body["idea"]
            save_opening(q, book, latest, draft)
            return 202, job_info(
                q.enqueue(new_id("job"), book, "revise" if revise else "proposal", body, expires, subject)
            )
        if route.startswith("proposals/"):
            current(latest and latest["id"] == ref)
            draft = read_opening(self.store, book_id, latest)
            if route.endswith("/edit"):
                row = edit_field(q, latest, body["field"], body["value"], key)
            elif route.endswith("/confirm"):
                row = q.proposals.confirm(ref, request_id=key, confirmed_by="guest", **body)
            else:
                row = q.proposals.answer(ref, request_id=key, **body)
            draft.pop("updated", None)
            draft["proposal_id"] = row["id"]
            if not route.endswith("/edit"):
                draft["answers"] = row["payload"]["answers"]
            save_opening(q, book, row, draft)
            return 200, proposal(row)
        current(latest and latest["status"] == "confirmed")
        if route == "books/:/writing-runs":
            current(latest["id"] == body["proposal_id"])
            return 201, run_info(
                writer.submit(book_id, latest["id"], mode="planning", target_chapters=[], request_id=key)
            )
        current(run and run["proposal_id"] == latest["id"] and not run.get("superseded_by_run_id"))
        action = route.split("/")[-1]
        if action == "execute":
            current(
                run["status"] == "queued"
                and run["document_bundle_digest"] == q.documents.bundle_digest(book_id)
            )
            lock = q.locks.get_active(book_id)
            current(lock and lock["owner_id"] == ref)
            return 202, job_info(q.enqueue(ref, book, run["mode"], {}, expires, subject))
        if action == "review":
            if body["decision"] == "recheck":
                return 200, self.recheck(book, directory, run, body["version"])
            current(bundle(directory, run, q.job(ref))["version"] == body["version"])
            result = writer.review(ref, request_id=key, decision=body["decision"], reason=body["reason"])
        elif action == "followup":
            result = writer.followup(ref, request_id=key, reply=body["reply"])
        elif action == "revise":
            result = writer.request_revision(ref, request_id=key, instructions=body["instructions"])
        elif action in ("start-drafting", "continue-next"):
            current(q.job(ref)["output_digest"] == manuscript(directory)[0])
            count = body["count"]
            if action == "start-drafting":
                result = writer.start_drafting(ref, request_id=key, target_chapters=list(range(1, count + 1)))
            else:
                result = writer.continue_next(ref, request_id=key, max_chapters=count, max_total_chapters=count)
        else:
            raise NotFoundError("未知操作")
        return 200, run_info(result)

    def recheck(self, book, directory, run, version):
        """为改过的材料建立新核验记录。原通过决定和原始运行保持不变。"""
        q = self.jobs
        current(run["status"] in ("awaiting_review", "approved"))
        current(manuscript(directory)[0] == version and q.job(run["id"])["output_digest"] != version)
        candidates = [
            row
            for row in q.writing.list_for_book(book["id"])
            if row["status"] in ("awaiting_review", "approved")
        ]
        current(candidates and candidates[0]["id"] == run["id"])
        identifier = new_id("run")
        source = source_version(q, book)
        docs = q.documents.bundle_digest(book["id"])
        timestamp = now()
        with self.store.transaction(immediate=True) as db:
            # 已经确认过的返修不能再次替换同一父任务。
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,status,target_chapters_json,"
                "parent_run_id,authorization_id,input_json,document_bundle_digest,output_document_bundle_digest,"
                "created_at,finished_at,session_id) SELECT ?,book_id,proposal_id,"
                "CASE WHEN mode='revision' AND status='approved' THEN 'drafting' ELSE mode END,"
                "'awaiting_gate',target_chapters_json,parent_run_id,authorization_id,?,?,?, ?,?,session_id "
                "FROM writing_runs WHERE id=?",
                (
                    identifier,
                    json.dumps({"recheck_of": run["id"]}),
                    docs,
                    docs,
                    timestamp,
                    timestamp,
                    run["id"],
                ),
            )
            db.execute(
                "INSERT INTO guest_jobs(id,book_id,operation,state,created,policy,input_version) "
                "VALUES(?,?,'recheck','saving',?,?,?)",
                (identifier, book["id"], timestamp, POLICY, source),
            )
        try:
            q.gate.evaluate(identifier)
            current(source_version(q, book) == source)
            q.backups.capture(book["id"], reason="guest-recheck:" + identifier)
            q.update(identifier, state="done", output_digest=version)
        except Exception:
            with self.store.transaction(immediate=True) as db:
                db.execute("UPDATE writing_runs SET status='check_failed' WHERE id=?", (identifier,))
                db.execute("UPDATE guest_jobs SET state='failed' WHERE id=?", (identifier,))
            raise
        return run_info(q.writing.get(identifier))

    def edit(self, book_id, route, body, key):
        docs = self.jobs.documents
        path = document_path(body["path"])
        doc = docs.get_document(book_id, path)
        if route.endswith("/impact"):
            return docs.impact(book_id, path, doc["content"], body["content"])
        current(body["expected_sha256"] == doc["sha256"])
        if route.endswith("/restore"):
            result = docs.restore(book_id, path, body["version_id"], request_id=key, actor="guest")
        else:
            result = docs.save(
                book_id, path, body["content"], expected_sha256=doc["sha256"], request_id=key, actor="guest"
            )
        return fields(result, "path version sha256")
