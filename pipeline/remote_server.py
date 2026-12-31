"""独立远程服务，无本机路由、目录浏览、平台装配及监督线程。"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template
from urllib.parse import quote

from .codex_runtime import load_codex_runtime
from .errors import AuthorizationError, ConflictError, NotFoundError, ValidationError
from .remote_access import (
    HOST,
    ROOT,
    STATIC,
    AccessIdentity,
    AccessKeysUnavailable,
    AccessMemberMismatch,
    RemoteAccessPolicy,
    TooLarge,
    check_entry,
    checked_bytes,
    inspect_tree,
    require,
    unique_dict,
)
from .remote_api import GuestAPI
from .remote_jobs import GuestJobs
from .skills_pin import load_project_snapshot
from .store import PipelineStore, now, payload_digest

WEB = Path(__file__).resolve().parents[1] / "web" / "guest"
ERRORS = {
    400: "请求内容无效，请检查输入。",
    401: "登录已失效，请重新登录。",
    403: "此操作未获授权，请刷新页面。",
    404: "找不到该资源。",
    409: "任务占用或版本已变化，请刷新后核对。",
    413: "文件或请求过大，请缩小范围。",
    500: "处理失败，请联系作者核对。",
    503: "朋友工作台已暂停。",
}


class GuestHandler(BaseHTTPRequestHandler):
    server_version = "Penzhen"
    sys_version = ""
    timeout = 20

    def log_message(self, *args):
        pass

    def respond(self, status, value, media="application/json; charset=utf-8", *, style_nonce=None):
        raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; base-uri 'none'; object-src 'none'; "
            "frame-ancestors 'none'; form-action 'self'; img-src 'self'"
            + (f"; style-src 'nonce-{style_nonce}'" if style_nonce else ""),
        )
        if media == "application/zip":
            self.send_header("Content-Disposition", 'attachment; filename="manuscript.zip"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def header(self, name):
        values = self.headers.get_all(name, [])
        require(len(values) == 1)
        return values[0]

    def error(self, status):
        self.respond(status, {"error": ERRORS[status]})

    def access_error(self, stage, exc):
        # 仅写固定阶段与异常类型，不记录令牌、邮箱、请求路径和异常正文。
        kind = type(exc).__name__
        print(time.strftime("%Y-%m-%d %H:%M:%S"), "guest-auth", stage, kind, file=sys.stderr)
        status = 401
        message = "未能验证登录身份。请使用受邀邮箱重新登录。"
        if isinstance(exc, AccessKeysUnavailable):
            status, message = 503, "暂时无法获取登录验证所需的公钥。请稍后重试。"
        elif isinstance(exc, sqlite3.Error):
            status, message = 503, "暂时无法读取书桌成员信息。请稍后重试。"
        elif stage == "host":
            message = "请从朋友工作台的公网地址进入。如仍失败，请联系作者核对隧道的 Host 设置。"
        elif stage == "assertion":
            message = "工作台没有收到有效的登录凭据。请重试，或使用受邀邮箱重新登录。"
        elif kind == "ExpiredSignatureError":
            message = ERRORS[401]
        elif isinstance(exc, AccessMemberMismatch):
            message = "当前邮箱无权访问共享书桌。请切换到其他获准的邮箱。"
        elif stage == "member":
            message = "无法确认个人登录身份。请使用获准的邮箱重新登录。"
        if self.command not in ("GET", "HEAD") or self.path.partition("?")[0] != "/":
            return self.respond(status, {"error": message})
        home = "https://" + HOST + "/"
        nonce = secrets.token_urlsafe(18)
        login = ""
        if status == 401 and stage != "host":
            logout = home + "cdn-cgi/access/logout?returnTo=" + quote(home, safe="")
            login = (
                f'<a class="primary" href="{logout}">退出并重新登录</a>'
                "<small>这会同时退出该团队下其他受 Cloudflare Access 保护的应用。</small>"
            )
        page = Template((WEB / "access-error.html").read_text(encoding="utf-8")).substitute(
            nonce=nonce,
            home=home,
            message=message,
            login=login,
            title="需要验证身份" if status == 401 else "验证服务暂不可用",
        )
        self.respond(status, page.encode(), "text/html; charset=utf-8", style_nonce=nonce)

    def handle_guest(self):
        api = self.server.api
        jobs = api.jobs
        if not jobs.live():
            return self.error(503)
        stage = "host"
        try:
            require(self.header("Host").lower() == HOST)
            stage = "assertion"
            token = self.header("Cf-Access-Jwt-Assertion")
            stage = "verify"
            claims = jobs.identity.verify(token)
            stage = "member"
            membership = jobs.identity.membership
            email = membership.authorize(claims)
            if membership.cloudflare:
                # 应用决定书桌归属。换邮箱或重新加入仅改变操作者身份。
                subject = payload_digest([jobs.identity.owner, claims["sub"], email])
            else:
                subject = payload_digest([jobs.identity.owner, claims["sub"]])
                self.server.bind_subject(payload_digest([jobs.identity.owner, email]), subject)
            session = hmac.new(
                self.server.secret, f"{subject}:{claims['exp']}:{claims['iat']}".encode(), hashlib.sha256
            ).hexdigest()
        except Exception as exc:  # noqa: BLE001 -- 任何验证异常均拒绝，不透传异常正文。
            return self.access_error(stage, exc)
        try:
            route, ref, query = jobs.policy.authorize_route(self.command, self.path)
            if route in STATIC:
                mime = {
                    "/": "text/html",
                    "/guest.js": "text/javascript",
                    "/guest.css": "text/css",
                    "/style.css": "text/css",
                    "/favicon.svg": "image/svg+xml",
                }[route]
                return self.respond(200, (WEB / STATIC[route]).read_bytes(), mime + "; charset=utf-8")
            if self.command == "POST":
                require(self.header("Origin") == "https://" + HOST)
                if not hmac.compare_digest(self.header("X-Pipeline-Session"), session):
                    return self.respond(403, {"error": "书桌会话已更新，请恢复会话。", "refresh_session": True})
                key = self.header("Idempotency-Key").strip()
                require(0 < len(key) <= 128 and not self.headers.get("Transfer-Encoding"))
                require(self.headers.get_content_type() == "application/json")
                size = int(self.header("Content-Length"))
                if not 0 < size <= 1048576:
                    return self.error(413)
                body = json.loads(self.rfile.read(size).decode(), object_pairs_hook=unique_dict)
            with jobs.lock:
                require(jobs.live() and time.time() < claims["exp"])
                if route == "bootstrap":
                    if not self.server.first_bootstrap:
                        self.server.first_bootstrap = True
                        print(time.strftime("%Y-%m-%d %H:%M:%S"), "guest-auth bootstrap accepted", flush=True)
                    result = (
                        200,
                        {
                            "role": "guest",
                            "session": session,
                            "shared": membership.shared,
                            "books": api.books(),
                            "metrics": api.metrics(),
                        },
                    )
                elif self.command == "GET":
                    result = (200, api.read(route, ref, query, subject))
                else:
                    result = api.write(route, ref, body, key, claims["exp"], subject)
            require(jobs.live() and time.time() < claims["exp"])
            if isinstance(result[1], bytes):
                return self.respond(*result, "application/zip")
            self.respond(*result)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except AuthorizationError:
            self.error(403)
        except NotFoundError:
            self.error(404)
        except TooLarge:
            self.error(413)
        except (ConflictError, sqlite3.IntegrityError):
            self.error(409)
        except (ValidationError, ValueError, TypeError, KeyError, RecursionError):
            self.error(400)
        except Exception:  # noqa: BLE001 -- 绝不向浏览器透传内部错误。
            self.error(500)

    do_GET = do_HEAD = do_POST = handle_guest


class GuestServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, address, policy, identity):
        super().__init__(address, GuestHandler)
        try:
            self.secret = secrets.token_bytes(32)
            self.first_bootstrap = False
            db_path = policy.private / "pipeline.db"
            if db_path.exists():
                # 先只读核对，避免 PipelineStore 在未绑定的旧库上运行迁移。
                check_entry(db_path)
                with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True) as existing:
                    tables = {
                        row[0] for row in existing.execute("SELECT name FROM sqlite_master WHERE type='table'")
                    }
                    require("guest_owner" in tables)
                    owner = existing.execute("SELECT subject FROM guest_owner WHERE singleton=1").fetchone()
                    require(owner and owner[0] == identity.owner)
                    for book_id, directory, publish in existing.execute(
                        "SELECT id,directory,publish_enabled FROM books"
                    ):
                        require(policy.ensure_existing_book(directory).name == book_id and not publish)
            self.store = PipelineStore(db_path)
            with self.store.transaction() as db:
                db.executescript(Path(__file__).with_name("remote_schema.sql").read_text(encoding="utf-8"))
                row = db.execute("SELECT subject FROM guest_owner WHERE singleton=1").fetchone()
                if not row:
                    require(not db.execute("SELECT 1 FROM books LIMIT 1").fetchone())
                    db.execute("INSERT INTO guest_owner(singleton,subject) VALUES(1,?)", (identity.owner,))
                else:
                    require(row[0] == identity.owner)
            for book in self.store.list_books():
                require(
                    policy.ensure_existing_book(book["directory"]).name == book["id"]
                    and not book["publish_enabled"]
                )
            self.api = GuestAPI(GuestJobs(self.store, policy, identity, load_project_snapshot()))
        except BaseException:
            super().server_close()
            raise

    def bind_subject(self, member, subject):
        with self.store.transaction(immediate=True) as db:
            # 保留旧单人库的绑定。共享库按邮箱分别固定首次验证通过的主体。
            legacy = db.execute("SELECT access_subject FROM guest_owner WHERE singleton=1").fetchone()[0]
            require(legacy is None or legacy == subject)
            row = db.execute("SELECT access_subject FROM guest_members WHERE member=?", (member,)).fetchone()
            if row is None:
                db.execute(
                    "INSERT OR IGNORE INTO guest_members(member,access_subject) VALUES(?,?)",
                    (member, subject),
                )
                row = db.execute(
                    "SELECT access_subject FROM guest_members WHERE member=?", (member,)
                ).fetchone()
            require(row and row[0] == subject)

    def service_actions(self):
        jobs = self.api.jobs
        if not jobs.live():
            jobs.stop.set()
            with jobs.lock:
                for event in jobs.events.values():
                    event.set()

    def server_close(self):
        self.api.jobs.close()
        super().server_close()


def create_guest_server(root, host, port, db_path):
    require(host == "127.0.0.1" and port == 8651 and Path(root).absolute() == ROOT)
    policy = RemoteAccessPolicy(ROOT)
    require(db_path is None or Path(db_path).absolute() == policy.private / "pipeline.db")
    require(not os.environ.get("PEN_PIPELINE_MODEL_CONFIG"))
    inspect_tree(policy.private)
    identity = AccessIdentity(policy.private)
    require(identity.enabled())
    checked_bytes(policy.private / "model-config.json", 65536)
    load_codex_runtime(policy.private / "model-config.json").validate_enforced()
    policy.books.mkdir(exist_ok=True)
    inspect_tree(policy.books)
    return GuestServer((host, port), policy, identity)


def main():
    parser = argparse.ArgumentParser(description="笔阵朋友实例，仅在本机管理")
    parser.add_argument("action", choices=["serve", "disable", "status", "resolve"])
    parser.add_argument("--job")
    parser.add_argument("--checked-stopped-and-reviewed", action="store_true")
    args = parser.parse_args()
    if args.action == "serve":
        with create_guest_server(ROOT, "127.0.0.1", 8651, None) as server:
            threading.Thread(target=server.api.jobs.identity.warm_keys, daemon=True).start()
            print("朋友实例已监听 127.0.0.1:8651，仅接受已验证的 Access 请求。按 Ctrl+C 停止。")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                return
        return
    private = RemoteAccessPolicy(ROOT).private
    check_entry(private)
    if args.action == "disable":
        try:
            (private / "DISABLED").touch(exist_ok=False)
        except FileExistsError:
            pass
        print("已设置持久停用标记。请核对运行任务退出情况及朋友域名的入口。")
        return
    db = private / "pipeline.db"
    check_entry(db)
    if args.action == "resolve":
        require(args.job and args.checked_stopped_and_reviewed and (private / "DISABLED").is_file())
        with sqlite3.connect(db.as_uri() + "?mode=rw", uri=True) as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                "UPDATE guest_jobs SET state='resolved' WHERE id=? AND state='unknown'", (args.job,)
            ).rowcount
            require(changed == 1)
            stamp = now()
            conn.execute(
                "UPDATE writing_runs SET status='interrupted',finished_at=? "
                "WHERE id=? AND status IN ('queued','running','awaiting_gate','awaiting_review')",
                (stamp, args.job),
            )
            conn.execute(
                "UPDATE book_locks SET released_at=?,release_reason='guest_reconciled' "
                "WHERE owner_id=? AND released_at IS NULL",
                (stamp, args.job),
            )
            conn.execute(
                "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) "
                "SELECT book_id,'guest.reconciled','guest_job',id,'author','{}',? FROM guest_jobs WHERE id=?",
                (stamp, args.job),
            )
        print("已记录人工核对，保留原有书稿与审批记录。未重跑任务。")
        return
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        rows = conn.execute(
            "SELECT state,approval,count(*),sum(usage),avg(latency_ms) FROM guest_jobs GROUP BY state,approval"
        ).fetchall()
        print("存在停用标记", os.path.lexists(private / "DISABLED"))
        print("状态 / 审批 / 数量 / 审批 token / 平均审批毫秒")
        for row in rows:
            print(*row)
        for job in conn.execute("SELECT id,book_id,operation,created FROM guest_jobs WHERE state='unknown'"):
            print("待核对", *job)
        print("写作 token", conn.execute("SELECT coalesce(sum(tokens),0) FROM writing_runs").fetchone()[0])


if __name__ == "__main__":
    main()
