"""笔阵 MVP P1 的本地 API 与静态界面。

P1 只开放本机新书登记、开书建议、回答问题与确认；所有 POST 均要求本机会话、
同源检查和 Idempotency-Key。没有平台动作、草稿、正文写入或自动续写接口。
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import secrets
import threading
import time
import difflib
from itertools import zip_longest
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import __version__
from .book_admin import BookAdminService
from .book_locks import BookLockService
from .documents import DocumentService
from .errors import AuthorizationError, ConflictError, NotFoundError, PipelineError, ValidationError
from .environment import EnvironmentService, SetupActionManager
from .error_catalog import CATALOG
from .authorizations import ContinueAuthorizationService
from .author_verify import AuthorPreviewVerifier
from .console import read_console
from .gates import project_writing_gate
from .global_review import GlobalReviewService
from .market_context import ReportMarketContextProvider, market_report_library
from .market_workbench import MarketWorkbenchService
from .metrics import RequestMetrics, metrics_report, normalized_route
from .observability import PerformanceRecorder, default_logger
from .proposals import CodexProposalGenerator, ProposalGenerationError, ProposalService
from .publishing import PublishingBridge
from .publisher_http import HttpPublisherGateway
from .release_profiles import ReleaseProfileNotDue, ReleaseProfileService
from .remote_access import RemoteAccessPolicy
from .settings import AppSettingsService
from .skills_pin import PinnedSkillSnapshot, load_project_snapshot
from .status import CURRENT_PHASE, FEATURE_STATE, PHASES
from .store import DEFAULT_DB, PipelineStore, ROOT, canonical_json, now
from .supervisor import SupervisorService
from .writing import WritingRunService
from .workspaces import create_workspace, pick_local_directory
from .workspace_integrity import WorkspaceIntegrity

DEFAULT_PORT = 8650
DEFAULT_WEB_DIR = ROOT / "web" / "pipeline_v4"


def side_by_side_diff(before: str, after: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    old, new = before.splitlines(), after.splitlines()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new).get_opcodes():
        if tag == "equal":
            rows.extend({"left": line, "right": line, "kind": "same"} for line in old[i1:i2])
        elif tag == "replace":
            for left, right in zip_longest(old[i1:i2], new[j1:j2]):
                rows.append({"left": left, "right": right, "kind": "changed" if left is not None and right is not None else ("removed" if right is None else "added")})
        elif tag == "delete":
            rows.extend({"left": line, "right": None, "kind": "removed"} for line in old[i1:i2])
        elif tag == "insert":
            rows.extend({"left": None, "right": line, "kind": "added"} for line in new[j1:j2])
    return rows


def _publisher_stop_failed(result: Any) -> bool:
    """停止发布器返回失败且不是“本来就没在运行”时视为失败。"""

    if not isinstance(result, dict):
        return True
    if result.get("stopped"):
        return False
    detail = str(result.get("detail") or "")
    return not any(
        marker in detail for marker in ("没有运行中的发布器", "未在运行", "缺少 PID")
    )


class PipelineHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        store: PipelineStore,
        snapshot: PinnedSkillSnapshot,
        web_dir: pathlib.Path,
        *,
        quiet: bool = False,
        proposal_generator=None,
        writing_service=None,
        writing_gate=None,
        release_profile_service=None,
        publication_bridge=None,
        environment_service=None,
        setup_manager=None,
        market_context_provider=None,
        author_preview_verifier=None,
        workspace_integrity=None,
        remote_policy=None,
        document_service=None,
        global_review_service=None,
        supervisor_service=None,
        book_lock_service=None,
        book_admin_service=None,
        logger=None,
        perf=None,
        publisher_installer=None,
        publisher_runtime=None,
        settings_service=None,
        market_workbench_service=None,
    ):
        self.store = store
        self.remote_policy = remote_policy
        self.metrics = RequestMetrics()
        self.snapshot = snapshot
        self.quiet = quiet
        self.web_dir = web_dir
        self.session_token = secrets.token_urlsafe(32)
        self.logger = logger or default_logger(_default_logger_root(store))
        self.perf = perf or PerformanceRecorder(store)
        self.settings = settings_service or AppSettingsService(store)
        self.market_workbench = market_workbench_service or MarketWorkbenchService(
            store, logger=self.logger, perf=self.perf
        )
        self.book_locks = book_lock_service or BookLockService(store)
        self.book_admin = book_admin_service or BookAdminService(store, locks=self.book_locks)
        self.documents = document_service or DocumentService(store, locks=self.book_locks)
        generator = proposal_generator or CodexProposalGenerator(
            artifact_root=pathlib.Path(store.path).parent / "pipeline-artifacts" / "proposals"
        )
        self.proposal_service = ProposalService(store, generator)
        self.writing_service = writing_service or WritingRunService(
            store, snapshot, artifact_root=pathlib.Path(store.path).parent / "pipeline-artifacts" / "writing",
            codex_home=pathlib.Path(store.path).parent / "pipeline-codex-home",
            locks=self.book_locks, documents=self.documents, perf=self.perf, logger=self.logger,
        )
        self.writing_gate = writing_gate
        self.release_profile_service = release_profile_service or ReleaseProfileService(
            store, snapshot, artifact_root=pathlib.Path(store.path).parent / "pipeline-artifacts" / "release-profile",
            codex_home=pathlib.Path(store.path).parent / "pipeline-codex-home",
        )
        self.writing_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="penzhen-writer")
        self.publication_bridge = publication_bridge or PublishingBridge(store, HttpPublisherGateway())
        self.environment_service = environment_service or EnvironmentService(
            publisher_installer=publisher_installer, publisher_runtime=publisher_runtime,
        )
        self.setup_manager = setup_manager or SetupActionManager(
            self.environment_service, snapshot, logger=self.logger, perf=self.perf,
        )
        self.market_context_provider = market_context_provider or ReportMarketContextProvider()
        self.author_preview_verifier = author_preview_verifier or AuthorPreviewVerifier(
            store, self.publication_bridge.gateway, publisher_dir=self.environment_service.publisher_dir,
            artifact_root=pathlib.Path(store.path).parent / "pipeline-artifacts" / "publishing",
        )
        self.workspace_integrity = workspace_integrity or WorkspaceIntegrity(
            store, snapshot_root=pathlib.Path(store.path).parent / "workspace-snapshots"
        )
        self.global_review_service = global_review_service or GlobalReviewService(
            store, snapshot,
            artifact_root=pathlib.Path(store.path).parent / "pipeline-artifacts" / "global-review",
            codex_home=pathlib.Path(store.path).parent / "pipeline-codex-home",
            locks=self.book_locks, perf=self.perf, logger=self.logger,
        )
        # 默认监督器不自行记录 tick 性能点；由后台循环仅在确有会话/动作时记录，
        # 避免空转时每 2 秒写入一条无意义的 supervisor.tick。
        self.supervisor_service = supervisor_service or SupervisorService(
            store, self.writing_service, perf=None, logger=self.logger,
        )
        self._supervisor_perf_managed = getattr(self.supervisor_service, "perf", None) is None
        self._supervisor_stop = threading.Event()
        self._supervisor_thread = threading.Thread(
            target=self._supervisor_loop, name="penzhen-supervisor", daemon=True,
        )
        super().__init__(
            address,
            lambda *args, **kwargs: PipelineRequestHandler(
                *args, directory=str(web_dir), **kwargs
            ),
        )
        self._supervisor_thread.start()

    def server_close(self) -> None:
        self._supervisor_stop.set()
        try:
            self._supervisor_thread.join(timeout=2)
        except Exception:
            pass
        self.writing_executor.shutdown(wait=False, cancel_futures=True)
        super().server_close()

    def _supervisor_loop(self) -> None:
        while not self._supervisor_stop.is_set():
            try:
                started = time.perf_counter()
                result = self.supervisor_service.tick()
                if self._supervisor_perf_managed:
                    self._record_supervisor_tick(result, started)
                for item in result.get("started", []) if isinstance(result, dict) else []:
                    run_id = item.get("run_id") if isinstance(item, dict) else None
                    if not run_id:
                        continue
                    self.writing_executor.submit(self._execute_and_gate, run_id)
                    try:
                        self.logger.log(
                            "INFO", "supervisor.run.submitted", run_id=run_id,
                            session_id=item.get("session_id"),
                        )
                    except Exception:
                        pass
                if isinstance(result, dict) and result.get("errors"):
                    try:
                        self.logger.log("WARNING", "supervisor.tick.errors", count=len(result["errors"]))
                    except Exception:
                        pass
            except Exception as exc:
                try:
                    self.logger.log("ERROR", "supervisor.loop.failed", error=type(exc).__name__)
                except Exception:
                    pass
            self._supervisor_stop.wait(2.0)

    def _record_supervisor_tick(self, result: Any, started: float) -> None:
        """只在 tick 实际检查到会话或产生动作/错误时记录性能点。"""

        if not isinstance(result, dict):
            return
        if not (result.get("checked") or result.get("started") or result.get("errors")):
            return
        try:
            self.perf.record(
                "supervisor.tick", (time.perf_counter() - started) * 1000.0,
                metadata={
                    "checked": result.get("checked", 0),
                    "started": len(result.get("started") or []),
                    "completed": len(result.get("completed") or []),
                    "errors": len(result.get("errors") or []),
                },
            )
        except Exception:
            pass

    def _execute_and_gate(self, run_id: str) -> None:
        try:
            result = self.writing_service.execute(run_id)
            if result["status"] == "awaiting_gate":
                gate = self.writing_gate or project_writing_gate(self.store, self.snapshot)
                started = time.perf_counter()
                try:
                    gate.evaluate(run_id)
                except Exception:
                    try:
                        self.logger.log("ERROR", "writing.gate.failed", run_id=run_id)
                    except Exception:
                        pass
                    raise
                else:
                    try:
                        self.logger.log("INFO", "writing.gate.finished", run_id=run_id)
                    except Exception:
                        pass
                finally:
                    try:
                        self.perf.record(
                            "writing.gate.evaluate", (time.perf_counter() - started) * 1000.0,
                            run_id=run_id, metadata={"run_id": run_id},
                        )
                    except Exception:
                        pass
            try:
                final = self.writing_service.get(run_id)
                self.workspace_integrity.capture(
                    final["book_id"], reason="after-writing:" + run_id + ":" + final["status"]
                )
            except Exception:
                pass
        except Exception:
            import sys
            print("pipeline writing worker error", file=sys.stderr)

    def _execute_global_review(self, review_id: str) -> None:
        started = time.perf_counter()
        try:
            result = self.global_review_service.execute(review_id)
            try:
                self.logger.log(
                    "INFO", "global_review.execute.finished", run_id=review_id,
                    status=result.get("status") if isinstance(result, dict) else None,
                )
            except Exception:
                pass
        except Exception as exc:
            try:
                self.logger.log(
                    "ERROR", "global_review.execute.failed", run_id=review_id,
                    error=type(exc).__name__,
                )
            except Exception:
                pass
            import sys
            print("pipeline global review worker error", file=sys.stderr)
        finally:
            if getattr(self.global_review_service, "perf", None) is None:
                try:
                    self.perf.record(
                        "global_review.execute", (time.perf_counter() - started) * 1000.0,
                        run_id=review_id, metadata={"status": "finished"},
                    )
                except Exception:
                    pass


def _default_logger_root(store: PipelineStore) -> pathlib.Path:
    try:
        if pathlib.Path(store.path).resolve() == DEFAULT_DB.resolve():
            return ROOT
    except OSError:
        pass
    return pathlib.Path(store.path).parent


class PipelineRequestHandler(SimpleHTTPRequestHandler):
    server: PipelineHTTPServer

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(fmt, *args)

    def parse_request(self) -> bool:
        self._request_id = secrets.token_hex(8)
        result = super().parse_request()
        if result:
            self._metrics_started = time.perf_counter()
        return result

    def log_request(self, code="-", size="-") -> None:
        try:
            path = getattr(self, "path", "")
            if path.startswith("/api/pipeline/") and hasattr(self, "_metrics_started"):
                status = int(code) if str(code).isdigit() else 500
                duration = time.perf_counter() - self._metrics_started
                self.server.metrics.record(self.command, path, status, duration)
                route = normalized_route(path)
                try:
                    self.server.perf.record(
                        "http.request", duration * 1000.0,
                        metadata={"route": route, "method": self.command, "status": status},
                    )
                except Exception:
                    pass
                try:
                    self.server.logger.log(
                        "ERROR" if status >= 400 else "INFO", "http.request",
                        request_id=getattr(self, "_request_id", None), method=self.command,
                        route=route, status=status, duration_ms=round(duration * 1000.0, 1),
                    )
                except Exception:
                    pass
        except Exception:
            pass
        super().log_request(code, size)

    def end_headers(self) -> None:
        request_id = getattr(self, "_request_id", None)
        if request_id:
            self.send_header("X-Request-ID", request_id)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        super().end_headers()

    def send_json(self, value: Any, status: int = 200) -> None:
        body = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def health_payload(self) -> dict[str, Any]:
        snapshot = self.server.snapshot
        source = snapshot.manifest["source"]
        return {
            "ok": True,
            "service": "penzhen-pipeline",
            "version": __version__,
            "current_phase": CURRENT_PHASE,
            "read_only": False,
            "write_api_enabled": True,
            "write_scope": "P1 本机开书建议/回答/确认；无平台动作",
            "database": {"schema_version": self.server.store.schema_version()},
            "skills": {
                "snapshot_id": snapshot.snapshot_id,
                "label": snapshot.label(),
                "declared_version": snapshot.manifest["declared_version"],
                "commit": source["commit"],
                "skills_tree": source["skills_tree"],
                "file_count": snapshot.manifest["file_count"],
                "personal_fork": snapshot.manifest["personal_fork"],
                "upstream_notice": snapshot.manifest["upstream_notice"],
                "integrity": "verified",
            },
        }

    def overview_payload(self) -> dict[str, Any]:
        books = self.server.store.list_books()
        with self.server.store.transaction() as db:
            authorizations = int(db.execute("SELECT COUNT(*) FROM continue_authorizations").fetchone()[0])
            proposals = int(db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0])
        return {
            "books": books,
            "counts": {"books": len(books), "continue_authorizations": authorizations, "proposals": proposals},
            "empty_message": "尚无生产书籍。请先登记一本新书，再写下你的创作想法；本界面不创建示例书或假进度。",
        }

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed = urllib.parse.urlsplit(origin)
        host_header = self.headers.get("Host", "")
        return (
            parsed.scheme == "http"
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            and parsed.netloc == host_header
            and parsed.port == self.server.server_port
        )

    def _json_body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValidationError("Content-Length 无效") from exc
        if length <= 0 or length > 262144:
            raise ValidationError("请求体为空或超过 256 KB")
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("请求体不是有效 UTF-8 JSON") from exc
        if not isinstance(value, dict):
            raise ValidationError("请求体必须是 JSON 对象")
        return value

    def _require_write_auth(self) -> str:
        if not self._origin_allowed():
            raise AuthorizationError("只允许同源本机工作台写入")
        if self.headers.get("X-Pipeline-Session") != self.server.session_token:
            raise AuthorizationError("页面会话已过期，请刷新工作台")
        key = (self.headers.get("Idempotency-Key") or "").strip()
        if not key or len(key) > 128:
            raise ValidationError("写操作必须带 1–128 位的 Idempotency-Key")
        return key

    def _book_detail(self, book_id: str) -> dict[str, Any]:
        book = self.server.store.get_book(book_id)
        rows = self.server.proposal_service.list_for_book(book_id)
        active = any(run["status"] in {"queued", "running"} for run in self.server.writing_service.list_for_book(book_id))
        if active:
            integrity = {"status": "in_progress", "note": "写作任务进行中，完成后会自动建立文件快照"}
        else:
            try:
                integrity = self.server.workspace_integrity.check(book_id)
            except OSError:
                integrity = {"status": "error", "note": "无法读取工作目录，请检查文件权限"}
        book = self.server.store.get_book(book_id)
        detail = {
            "book": book,
            "proposals": rows,
            "latest_proposal": rows[0] if rows else None,
            "writing_runs": self.server.writing_service.list_for_book(book_id),
            "integrity": integrity,
        }
        if self.server.remote_policy:
            detail["book_lock"] = self._active_book_lock(book_id)
            return detail
        detail["release_profile"] = self.server.release_profile_service.existing(book_id)
        try:
            detail["documents"] = self.server.documents.list_documents(book_id)
        except OSError:
            detail["documents"] = []
            detail["documents_error"] = "无法读取文档目录，请检查文件权限"
        detail["global_reviews"] = self.server.global_review_service.list_for_book(book_id)
        detail["supervisor_sessions"] = self.server.supervisor_service.list_for_book(book_id)
        detail["book_lock"] = self._active_book_lock(book_id)
        try:
            detail["publisher_share"] = self.server.publication_bridge.current_book_share(
                book_id, include_diagnostics=False
            )
        except Exception:
            detail["publisher_share"] = None
        return detail

    def _active_book_lock(self, book_id: str) -> dict[str, Any] | None:
        """只读查询活动锁，不触发过期锁回收写事务。"""

        try:
            locks = self.server.book_locks.list_for_book(book_id)
        except Exception:
            return None
        for lock in locks:
            if isinstance(lock, dict) and lock.get("released_at") is None:
                return lock
        return None

    def _review_snapshot_dir(self, run: dict[str, Any]) -> str | None:
        """审阅包缺正文时的快照来源：优先本轮写后快照，否则取运行结束前最新快照。"""

        with self.server.store.transaction() as db:
            row = db.execute(
                "SELECT snapshot_dir FROM workspace_snapshots WHERE book_id=? AND reason LIKE ? "
                "ORDER BY created_at DESC,rowid DESC LIMIT 1",
                (run["book_id"], f"after-writing:{run['id']}:%"),
            ).fetchone()
            if row is None:
                cutoff = run.get("finished_at") or run.get("started_at") or run.get("created_at")
                row = db.execute(
                    "SELECT snapshot_dir FROM workspace_snapshots WHERE book_id=? AND created_at<=? "
                    "ORDER BY created_at DESC,rowid DESC LIMIT 1",
                    (run["book_id"], cutoff),
                ).fetchone()
        return row["snapshot_dir"] if row else None

    def _execute_and_gate(self, run_id: str) -> None:
        self.server._execute_and_gate(run_id)

    def _execute_global_review(self, review_id: str) -> None:
        self.server._execute_global_review(review_id)

    def _log_http_error(self, code: str, status: int) -> None:
        try:
            self.server.logger.log(
                "ERROR", "http.error",
                request_id=getattr(self, "_request_id", None), code=code, status=status,
                route=normalized_route(getattr(self, "path", "")),
            )
        except Exception:
            pass

    def _send_error(self, exc: Exception) -> None:
        if isinstance(exc, (ValidationError, AuthorizationError, ConflictError, NotFoundError)):
            status = 400 if isinstance(exc, ValidationError) else 403 if isinstance(exc, AuthorizationError) else 409 if isinstance(exc, ConflictError) else 404
            self._log_http_error(exc.code, status)
            return self.send_json({"error": str(exc), "code": exc.code}, status)
        if isinstance(exc, (ProposalGenerationError, PipelineError)):
            code = getattr(exc, "code", "E_PROPOSAL_GENERATION")
            self._log_http_error(code, 502)
            return self.send_json({"error": str(exc), "code": code}, 502)
        self._log_http_error("E_INTERNAL", 500)
        return self.send_json({"error": "本地服务内部错误；请查看服务终端日志", "code": "E_INTERNAL"}, 500)

    def _record_perf(self, name: str, started: float, *, book_id: str | None = None,
                     metadata: dict[str, Any] | None = None) -> None:
        try:
            self.server.perf.record(
                name, (time.perf_counter() - started) * 1000.0,
                book_id=book_id, metadata=metadata or {},
            )
        except Exception:
            pass

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if self.server.remote_policy:
            try:
                self.server.remote_policy.authorize_route("GET", parsed.path)
            except PipelineError as exc:
                return self._send_error(exc)
        if parsed.path == "/api/pipeline/health":
            return self.send_json(self.health_payload())
        if parsed.path == "/api/pipeline/metrics":
            return self.send_json(metrics_report(self.server))
        if parsed.path == "/api/pipeline/bootstrap":
            return self.send_json({"session": self.server.session_token, "version": __version__})
        if parsed.path == "/api/pipeline/overview":
            return self.send_json(self.overview_payload())
        if parsed.path == "/api/pipeline/capabilities":
            return self.send_json({
                    "current_phase": CURRENT_PHASE,
                    "phases": PHASES,
                    "features": FEATURE_STATE,
                    "role": "guest" if self.server.remote_policy else "author",
                    "remote_root": str(self.server.remote_policy.root) if self.server.remote_policy else None,
                    "note": "未列出的功能尚未开放；市场情报模块保持独立，不在此调用。",
                })
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)", parsed.path)
        if match:
            try:
                return self.send_json(self._book_detail(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/proposals/([A-Za-z0-9-]+)", parsed.path)
        if match:
            try:
                return self.send_json(self.server.proposal_service.get(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/writing-runs/([A-Za-z0-9-]+)/final-message", parsed.path)
        if match:
            try:
                run = self.server.writing_service.get(match.group(1))
            except PipelineError as exc:
                return self._send_error(exc)
            available = False
            message = ""
            raw_path = run.get("last_message_path")
            if raw_path:
                try:
                    path = pathlib.Path(raw_path)
                    if path.is_file():
                        message = path.read_text(encoding="utf-8", errors="replace")[:200_000]
                        available = True
                except (OSError, TypeError, ValueError):
                    available = False
                    message = ""
            return self.send_json({"run_id": match.group(1), "available": available, "message": message})
        match = re.fullmatch(r"/api/pipeline/writing-runs/([A-Za-z0-9-]+)", parsed.path)
        if match:
            try:
                return self.send_json(self.server.writing_service.get(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/writing-runs/([A-Za-z0-9-]+)/review-bundle", parsed.path)
        if match:
            try:
                run = self.server.writing_service.get(match.group(1))
                proposal = self.server.proposal_service.get(run["proposal_id"])
                latest = self.server.proposal_service.latest(run["book_id"])
                if run["status"] not in {"awaiting_review", "approved"} or proposal["status"] != "confirmed" or not latest or latest["id"] != proposal["id"]:
                    raise ConflictError("这份规划不是当前最新确认版本下的待审规划，不能审阅")
                book = self.server.store.get_book(run["book_id"])
                base = pathlib.Path(book["directory"]).resolve()
                if self.server.remote_policy: self.server.remote_policy.ensure_existing_book(base)
                files = []
                folders = ("设定", "大纲") if run["mode"] == "planning" else ("正文",)
                show_all = urllib.parse.parse_qs(parsed.query).get("all") == ["1"]
                target_numbers = set(run["target_chapters"])
                for folder in folders:
                    for path in sorted((base / folder).rglob("*.md"))[:40]:
                        if run["mode"] != "planning" and not show_all:
                            match_number = re.search(r"第\s*(\d+)\s*章", path.name)
                            if not match_number or int(match_number.group(1)) not in target_numbers:
                                continue
                        if path.is_file():
                            files.append({"path": path.relative_to(base).as_posix(), "content": path.read_text(encoding="utf-8", errors="replace")[:120000]})
                if run["mode"] in {"drafting", "revision"}:
                    found_numbers = set()
                    for item in files:
                        match_number = re.search(r"第\s*(\d+)\s*章", pathlib.Path(item["path"]).name)
                        if match_number:
                            found_numbers.add(int(match_number.group(1)))
                    missing_targets = target_numbers - found_numbers
                    if show_all or missing_targets:
                        snapshot_dir = self._review_snapshot_dir(run)
                        if snapshot_dir:
                            snapshot_root = pathlib.Path(snapshot_dir)
                            for path in sorted((snapshot_root / "正文").rglob("*.md"))[:40]:
                                if not path.is_file():
                                    continue
                                match_number = re.search(r"第\s*(\d+)\s*章", path.name)
                                if not match_number:
                                    continue
                                number = int(match_number.group(1))
                                if number in found_numbers:
                                    continue
                                if not show_all and number not in target_numbers:
                                    continue
                                files.append({
                                    "path": path.relative_to(snapshot_root).as_posix(),
                                    "content": path.read_text(encoding="utf-8", errors="replace")[:120000],
                                    "from_snapshot": True,
                                })
                                found_numbers.add(number)
                    with self.server.store.transaction() as db:
                        prior = db.execute(
                            "SELECT snapshot_dir FROM workspace_snapshots WHERE book_id=? AND created_at<=? ORDER BY created_at DESC,rowid DESC LIMIT 1",
                            (run["book_id"], run["started_at"]),
                        ).fetchone()
                    if prior:
                        old_root = pathlib.Path(prior["snapshot_dir"])
                        for item in files:
                            old_path = old_root / item["path"]
                            if not old_path.is_file():
                                continue
                            old_text = old_path.read_text(encoding="utf-8", errors="replace")
                            if old_text != item["content"]:
                                item["previous_content"] = old_text
                                item["diff"] = side_by_side_diff(old_text, item["content"])
                return self.send_json({"run": {"id": run["id"], "mode": run["mode"], "status": run["status"], "proposal_id": run["proposal_id"],
                                               "target_chapters": run["target_chapters"], "authorization_id": run.get("authorization_id"),
                                               "readonly": run["status"] == "approved"}, "show_all": show_all,
                                       "book": {"id": book["id"], "title": book["title"], "publish_enabled": bool(book.get("publish_enabled"))}, "files": files})
            except (PipelineError, OSError) as exc:
                return self._send_error(exc if isinstance(exc, PipelineError) else ConflictError(f"无法读取规划文件：{exc}"))
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher", parsed.path)
        if match:
            try:
                return self.send_json(self.server.publication_bridge.publication_overview(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        if parsed.path == "/api/pipeline/setup/readiness":
            try:
                readiness = self.server.environment_service.readiness(self.server.snapshot)
                enabled = self.server.settings.publisher_enabled()
                readiness["publisher_enabled"] = enabled
                readiness["publisher_assembly"] = {
                    "enabled": enabled,
                    "note": "关闭时一键启动只处理写作环境；打开后检查发布器/Chrome/作者端登录",
                }
                return self.send_json(readiness)
            except PipelineError as exc:
                return self._send_error(exc)
        if parsed.path == "/api/pipeline/settings":
            try:
                return self.send_json({
                    "publisher_enabled": self.server.settings.publisher_enabled(),
                    "publisher_running": bool(
                        self.server.environment_service.publisher_runtime.is_running()
                    ),
                    "publisher_installed": bool(
                        self.server.environment_service.publisher_installer.status().get("installed")
                    ),
                })
            except Exception as exc:
                return self._send_error(exc)
        if parsed.path == "/api/pipeline/error-catalog":
            return self.send_json({"entries": CATALOG})
        if parsed.path == "/api/pipeline/market/reference":
            reference = self.server.market_context_provider.latest()
            return self.send_json({"available": reference is not None, "reference": reference})
        if parsed.path == "/api/pipeline/market/reports":
            return self.send_json({"reports": market_report_library()})
        if parsed.path == "/api/pipeline/market/workbench":
            try:
                kind = (urllib.parse.parse_qs(parsed.query).get("kind") or ["market"])[0]
                if kind not in ("market", "platform"):
                    raise ValidationError("kind 须为 market 或 platform")
                return self.send_json({
                    "kind": kind,
                    "reports": self.server.market_workbench.list_reports(kind),
                    "jobs": self.server.market_workbench.list_jobs(kind, limit=20),
                    "profiles": self.server.market_workbench.profiles(),
                    "resources": (
                        self.server.market_workbench.resources(2, "http")
                        if kind == "platform"
                        else None
                    ),
                })
            except PipelineError as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/market/jobs/([A-Za-z0-9-]+)", parsed.path)
        if match:
            try:
                return self.send_json(self.server.market_workbench.get_job(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        if parsed.path == "/api/pipeline/market/resources":
            try:
                query = urllib.parse.parse_qs(parsed.query)
                raw_workers = query.get("workers", ["2"])[0]
                try:
                    workers = int(raw_workers)
                except (TypeError, ValueError) as exc:
                    raise ValidationError("workers 必须是 1、2 或 4 的整数") from exc
                if workers not in (1, 2, 4):
                    raise ValidationError("workers 必须是 1、2 或 4 的整数")
                mode = query.get("mode", ["http"])[0]
                if mode not in ("http", "headed"):
                    raise ValidationError("mode 须为 http 或 headed")
                return self.send_json(self.server.market_workbench.resources(workers, mode))
            except PipelineError as exc:
                return self._send_error(exc)
        if parsed.path == "/api/pipeline/market/legacy-state":
            try:
                jobs = self.server.market_workbench.list_jobs(limit=10)
                return self.send_json({"jobs": jobs, "available": True})
            except PipelineError as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/consoles/(proposal|writing|release)/([A-Za-z0-9._-]+)", parsed.path)
        if match:
            kind, identifier = match.group(1), match.group(2)
            if kind == "writing":
                base = self.server.writing_service.artifact_root / "writing" / identifier
                events, stderr = base / "events.jsonl", base / "stderr.log"
            elif kind == "proposal":
                generator = self.server.proposal_service.generator
                root = getattr(generator, "artifact_root", None)
                if root is None:
                    return self.send_json({"exists": False, "lines": [], "truncated": False})
                safe = re.sub(r"[^A-Za-z0-9._-]", "_", identifier)[:80] or "proposal"
                base = pathlib.Path(root) / safe
                events, stderr = base / "proposal.events.jsonl", base / "proposal.stderr.log"
            else:
                base = self.server.release_profile_service.artifact_root / "release-profile" / identifier.replace("/", "_")[:100]
                events, stderr = base / "events.jsonl", base / "stderr.log"
            return self.send_json(read_console(events, stderr))
        match = re.fullmatch(r"/api/pipeline/setup/jobs/([A-Za-z0-9._-]+)", parsed.path)
        if match:
            try:
                return self.send_json(self.server.setup_manager.get(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/release-profile", parsed.path)
        if match:
            try:
                profile = self.server.release_profile_service.existing(match.group(1))
                if profile is None:
                    return self.send_json({"profile": None})
                return self.send_json({"profile": profile})
            except PipelineError as exc:
                return self._send_error(exc)
        query = urllib.parse.parse_qs(parsed.query)
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/documents", parsed.path)
        if match:
            try:
                return self.send_json(self.server.documents.list_documents(match.group(1)))
            except (PipelineError, OSError) as exc:
                return self._send_error(exc if isinstance(exc, PipelineError) else ConflictError(f"无法读取文档：{exc}"))
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/documents/content", parsed.path)
        if match:
            try:
                return self.send_json(self.server.documents.get_document(
                    match.group(1), query.get("path", [""])[0]
                ))
            except (PipelineError, OSError) as exc:
                return self._send_error(exc if isinstance(exc, PipelineError) else ConflictError(f"无法读取文档：{exc}"))
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/documents/history", parsed.path)
        if match:
            try:
                return self.send_json(self.server.documents.history(
                    match.group(1), query.get("path", [""])[0]
                ))
            except (PipelineError, OSError) as exc:
                return self._send_error(exc if isinstance(exc, PipelineError) else ConflictError(f"无法读取文档历史：{exc}"))
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/documents/diff", parsed.path)
        if match:
            try:
                try:
                    from_version = int(query.get("from_version", [""])[0])
                    to_version = int(query.get("to_version", [""])[0])
                except (TypeError, ValueError) as exc:
                    raise ValidationError("from_version/to_version 必须是整数") from exc
                return self.send_json(self.server.documents.diff(
                    match.group(1), query.get("path", [""])[0], from_version, to_version
                ))
            except (PipelineError, OSError) as exc:
                return self._send_error(exc if isinstance(exc, PipelineError) else ConflictError(f"无法比较文档版本：{exc}"))
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/global-reviews", parsed.path)
        if match:
            try:
                return self.send_json(self.server.global_review_service.list_for_book(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/global-reviews/([A-Za-z0-9-]+)", parsed.path)
        if match:
            try:
                return self.send_json(self.server.global_review_service.get(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/supervisors", parsed.path)
        if match:
            try:
                return self.send_json(self.server.supervisor_service.list_for_book(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/supervisors/([A-Za-z0-9-]+)", parsed.path)
        if match:
            try:
                return self.send_json(self.server.supervisor_service.get(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/share", parsed.path)
        if match:
            try:
                return self.send_json(self.server.publication_bridge.current_book_share(match.group(1)))
            except Exception as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/setup", parsed.path)
        if match:
            try:
                return self.send_json({
                    "installer": self.server.environment_service.publisher_installer.status(),
                    "runtime": self.server.environment_service.publisher_runtime.read(),
                    "running": self.server.environment_service.publisher_runtime.is_running(),
                })
            except Exception as exc:
                return self._send_error(exc)
        match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/locks", parsed.path)
        if match:
            try:
                return self.send_json(self.server.book_locks.list_for_book(match.group(1)))
            except PipelineError as exc:
                return self._send_error(exc)
        if parsed.path == "/api/pipeline/logs":
            try:
                try:
                    limit = int(query.get("limit", ["200"])[0])
                except (TypeError, ValueError) as exc:
                    raise ValidationError("limit 必须是整数") from exc
                try:
                    after_id = int(query.get("after_id", ["0"])[0])
                except (TypeError, ValueError) as exc:
                    raise ValidationError("after_id 必须是整数") from exc
                limit = max(1, min(500, limit))
                level = query.get("level", [None])[0] or None
                event = query.get("event", [None])[0] or None
                return self.send_json(self.server.logger.tail(
                    limit=limit, level=level, event=event, after_id=after_id
                ))
            except PipelineError as exc:
                return self._send_error(exc)
        if parsed.path.startswith("/api/"):
            return self.send_json({"error": "not found"}, 404)
        return super().do_GET()

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        try:
            if self.server.remote_policy:
                self.server.remote_policy.authorize_route("POST", parsed.path)
            key = self._require_write_auth()
            body = self._json_body()
            if parsed.path == "/api/pipeline/settings/publisher":
                enabled = body.get("enabled")
                if type(enabled) is not bool:
                    raise ValidationError("enabled 必须是布尔值")
                book_id = body.get("book_id")
                book_dir = body.get("book_dir")
                if book_id is not None and not isinstance(book_id, str):
                    raise ValidationError("book_id 必须是字符串")
                if book_dir is not None and not isinstance(book_dir, str):
                    raise ValidationError("book_dir 必须是字符串")
                book_id = (book_id or "").strip() or None
                book_dir = (book_dir or "").strip() or None
                payload = {"enabled": enabled, "book_id": book_id, "book_dir": book_dir}
                cached = self.server.store.run_command(key, "settings.publisher", payload)
                if cached is not None:
                    return self.send_json(cached)
                if enabled:
                    self.server.settings.set_publisher_enabled(True)
                    if book_id and book_dir:
                        job = self.server.setup_manager.start(
                            "start_publisher_service",
                            request_id=key,
                            params={"book_id": book_id, "book_dir": book_dir},
                        )
                        result = {"publisher_enabled": True, "needs_book": False, "job": job}
                    else:
                        result = {
                            "publisher_enabled": True,
                            "needs_book": True,
                            "message": "请先在书桌选择当前书，再启动发布器（只共享当前书目录）",
                        }
                else:
                    with self.server.store.transaction() as db:
                        active = db.execute(
                            "SELECT id FROM publisher_operations WHERE state NOT IN"
                            " ('SUCCEEDED','FAILED','CANCELLED','STOPPED','DONE') LIMIT 1"
                        ).fetchone()
                    if active is not None:
                        raise ConflictError("发布器有进行中的平台任务，不能关闭发布工作台")
                    stop_result = self.server.environment_service.publisher_runtime.stop()
                    if _publisher_stop_failed(stop_result):
                        detail = (
                            stop_result.get("detail")
                            if isinstance(stop_result, dict)
                            else ""
                        )
                        raise ConflictError(f"停止发布器失败：{detail or '未知原因'}")
                    self.server.settings.set_publisher_enabled(False)
                    result = {"publisher_enabled": False, "stop": stop_result}
                self.server.store.save_command_result(key, "settings.publisher", payload, result)
                return self.send_json(result)
            if parsed.path == "/api/pipeline/workspaces":
                payload = {
                    "parent_directory": str(body.get("parent_directory", "")),
                    "folder_name": str(body.get("folder_name", "")),
                }
                if self.server.remote_policy:
                    payload["parent_directory"] = str(self.server.remote_policy.inside(payload["parent_directory"], "工作目录父路径"))
                cached = self.server.store.run_command(key, "workspace.create", payload)
                if cached is not None:
                    return self.send_json(cached, 200)
                workspace = create_workspace(payload["parent_directory"], payload["folder_name"])
                self.server.store.save_command_result(key, "workspace.create", payload, workspace)
                return self.send_json(workspace, 201 if workspace["created"] else 200)
            if parsed.path == "/api/pipeline/workspaces/pick-directory":
                return self.send_json(pick_local_directory(str(body.get("initial_directory", ""))))
            if parsed.path == "/api/pipeline/setup/model-config":
                result = self.server.environment_service.configure_model_gateway(
                    base_url=str(body.get("base_url", "")), model=str(body.get("model", "")),
                    api_key=str(body.get("api_key", "")),
                )
                return self.send_json(result)
            if parsed.path == "/api/pipeline/setup/models":
                return self.send_json(self.server.environment_service.list_models(
                    base_url=str(body.get("base_url", "")), api_key=str(body.get("api_key", "")),
                ))
            if parsed.path == "/api/pipeline/setup/actions":
                action = str(body.get("action", ""))
                raw_params = body.get("params")
                params = dict(raw_params) if isinstance(raw_params, dict) else {}
                if action == "start_publisher_service" and params.get("book_id"):
                    book = self.server.store.get_book(str(params["book_id"]))
                    params["book_dir"] = book["directory"]
                job = self.server.setup_manager.start(action, request_id=key, params=params)
                return self.send_json(job, 202)
            if parsed.path == "/api/pipeline/market/generate":
                job = self.server.market_workbench.start_job("market", request_id=key)
                return self.send_json({"ok": True, "job_id": job["id"]}, 202)
            if parsed.path == "/api/pipeline/market/jobs":
                job = self.server.market_workbench.start_job(
                    str(body.get("kind", "")),
                    request_id=key,
                    date=body.get("date") or None,
                    profile=body.get("profile") or None,
                    collector_mode=body.get("collector_mode") or "http",
                    rank_workers=body.get("rank_workers", 2),
                    analysis_depth=body.get("analysis_depth") or "fast",
                )
                return self.send_json(job, 201)
            match = re.fullmatch(r"/api/pipeline/market/jobs/([A-Za-z0-9-]+)/cancel", parsed.path)
            if match:
                return self.send_json(self.server.market_workbench.cancel_job(match.group(1)))
            match = re.fullmatch(r"/api/pipeline/setup/jobs/([A-Za-z0-9._-]+)/cancel", parsed.path)
            if match:
                return self.send_json(self.server.setup_manager.cancel(match.group(1)))
            if parsed.path == "/api/pipeline/books":
                payload = {"title": body.get("title", ""), "directory": body.get("directory", ""),
                           "publish_enabled": body.get("publish_enabled") is True}
                cached = self.server.store.run_command(key, "book.create", payload)
                if cached is not None:
                    return self.send_json(cached, 200)
                title = str(payload["title"]).strip()
                directory = pathlib.Path(str(payload["directory"]))
                if self.server.remote_policy:
                    directory = self.server.remote_policy.ensure_existing_book(directory)
                if not directory.is_absolute() or not directory.is_dir():
                    raise ValidationError("请填写本机已存在书目录的绝对路径")
                if not title:
                    title = directory.name
                book = self.server.store.create_book(
                    title=title, directory=directory, platform_mode="complete", publish_enabled=payload["publish_enabled"]
                )
                try:
                    self.server.workspace_integrity.capture(book["id"], reason="book-created")
                except Exception:
                    pass
                self.server.store.save_command_result(key, "book.create", payload, book)
                return self.send_json(book, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/delivery", parsed.path)
            if match:
                enabled = body.get("publish_enabled")
                if not isinstance(enabled, bool):
                    raise ValidationError("publish_enabled 必须是布尔值")
                payload = {"book_id": match.group(1), "publish_enabled": enabled}
                cached = self.server.store.run_command(key, "book.delivery.update", payload)
                if cached is not None:
                    return self.send_json(cached)
                book = self.server.store.get_book(match.group(1))
                if book.get("platform_book_id") and not enabled:
                    raise ConflictError("平台作品已创建，不能关闭发布开关来假装撤回平台动作")
                with self.server.store.transaction(immediate=True) as db:
                    db.execute("UPDATE books SET publish_enabled=?,updated_at=? WHERE id=?",
                               (1 if enabled else 0, now(), book["id"]))
                    db.execute("INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                               (book["id"], "book.delivery_updated", "book", book["id"], "author",
                                canonical_json(payload), now()))
                updated = self.server.store.get_book(book["id"])
                self.server.store.save_command_result(key, "book.delivery.update", payload, updated)
                return self.send_json(updated)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/rename", parsed.path)
            if match:
                title = body.get("title")
                folder_name = body.get("folder_name")
                if title is not None and not isinstance(title, str):
                    raise ValidationError("title 必须是字符串")
                if folder_name is not None and not isinstance(folder_name, str):
                    raise ValidationError("folder_name 必须是字符串")
                result = self.server.book_admin.rename(
                    match.group(1), title=title, folder_name=folder_name,
                    request_id=key, actor="author",
                )
                return self.send_json(result)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/integrity/(keep|restore)", parsed.path)
            if match:
                payload = {"book_id": match.group(1), "action": match.group(2)}
                cached = self.server.store.run_command(key, "book.integrity.action", payload)
                if cached is not None:
                    return self.send_json(cached)
                if match.group(2) == "restore":
                    result = self.server.workspace_integrity.restore(match.group(1), request_id=key)
                else:
                    result = self.server.workspace_integrity.keep(match.group(1), request_id=key)
                self.server.store.save_command_result(key, "book.integrity.action", payload, result)
                return self.send_json(result)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/proposals", parsed.path)
            if match:
                started = time.perf_counter()
                market_reference = None
                if body.get("use_market_reference") is True:
                    market_reference = self.server.market_context_provider.latest()
                    if market_reference is None:
                        raise ValidationError("当前没有可用的现状分析结论，请取消选择或先生成最新报告")
                proposal = self.server.proposal_service.generate(
                    match.group(1), idea=str(body.get("idea", "")), request_id=key,
                    market_intel_ref=market_reference,
                )
                self._record_perf("proposal.generate", started, book_id=match.group(1),
                                  metadata={"used_market_reference": market_reference is not None})
                return self.send_json(proposal, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/proposals/revise", parsed.path)
            if match:
                started = time.perf_counter()
                proposal = self.server.proposal_service.revise(
                    match.group(1), instruction=str(body.get("instruction", "")), request_id=key,
                    field_edits=body.get("field_edits") if isinstance(body.get("field_edits"), list) else [],
                )
                self._record_perf("proposal.revise", started, book_id=match.group(1))
                return self.send_json(proposal, 201)
            match = re.fullmatch(r"/api/pipeline/proposals/([A-Za-z0-9-]+)/answers", parsed.path)
            if match:
                proposal = self.server.proposal_service.answer(
                    match.group(1), answers=body.get("answers"), request_id=key
                )
                return self.send_json(proposal)
            match = re.fullmatch(r"/api/pipeline/proposals/([A-Za-z0-9-]+)/confirm", parsed.path)
            if match:
                proposal = self.server.proposal_service.confirm(
                    match.group(1),
                    request_id=key,
                    accept_recommended=body.get("accept_recommended") is True,
                    confirmed_by="author",
                )
                return self.send_json(proposal)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/writing-runs", parsed.path)
            if match:
                run = self.server.writing_service.submit(
                    match.group(1),
                    str(body.get("proposal_id", "")),
                    mode=str(body.get("mode", "")),
                    target_chapters=body.get("target_chapters") or [],
                    request_id=key,
                    author_guidance=str(body.get("author_guidance", "")),
                )
                return self.send_json(run, 201)
            match = re.fullmatch(r"/api/pipeline/writing-runs/([A-Za-z0-9-]+)/execute", parsed.path)
            if match:
                run = self.server.writing_service.get(match.group(1))
                if run["status"] != "queued":
                    raise ConflictError("只有 queued 运行可以启动，不会自动重跑")
                self.server.writing_executor.submit(self._execute_and_gate, run["id"])
                return self.send_json({"id": run["id"], "accepted": True, "state": "queued"}, 202)
            match = re.fullmatch(r"/api/pipeline/writing-runs/([A-Za-z0-9-]+)/followup", parsed.path)
            if match:
                run = self.server.writing_service.followup(
                    match.group(1), reply=str(body.get("reply", "")), request_id=key
                )
                return self.send_json(run, 201)
            match = re.fullmatch(r"/api/pipeline/writing-runs/([A-Za-z0-9-]+)/cancel", parsed.path)
            if match:
                result = self.server.writing_service.cancel(match.group(1))
                return self.send_json(result)
            match = re.fullmatch(r"/api/pipeline/writing-runs/([A-Za-z0-9-]+)/review", parsed.path)
            if match:
                result = self.server.writing_service.review(
                    match.group(1), request_id=key, decision=str(body.get("decision", "")),
                    authority=str(body.get("authority", "manual")),
                    authorization_id=body.get("authorization_id") or None,
                    next_chapters=body.get("next_chapters") or [],
                    reason=str(body.get("reason", "")),
                )
                return self.send_json(result)
            match = re.fullmatch(r"/api/pipeline/writing-runs/([A-Za-z0-9-]+)/start-drafting", parsed.path)
            if match:
                run = self.server.writing_service.start_drafting(
                    match.group(1), target_chapters=body.get("target_chapters") or [], request_id=key
                )
                return self.send_json(run, 201)
            match = re.fullmatch(r"/api/pipeline/writing-runs/([A-Za-z0-9-]+)/continue-next", parsed.path)
            if match:
                raw_max = body.get("max_chapters", 3)
                raw_total = body.get("max_total_chapters", 1000)
                if isinstance(raw_max, bool) or isinstance(raw_total, bool):
                    raise ValidationError("max_chapters/max_total_chapters 必须是整数")
                try:
                    max_chapters = int(raw_max)
                    max_total_chapters = int(raw_total)
                except (TypeError, ValueError) as exc:
                    raise ValidationError("max_chapters/max_total_chapters 必须是整数") from exc
                run = self.server.writing_service.continue_next(
                    match.group(1), request_id=key,
                    max_chapters=max_chapters, max_total_chapters=max_total_chapters,
                )
                return self.send_json(run, 201)
            match = re.fullmatch(r"/api/pipeline/writing-runs/([A-Za-z0-9-]+)/revise", parsed.path)
            if match:
                run = self.server.writing_service.request_revision(
                    match.group(1), instructions=str(body.get("instructions", "")), request_id=key
                )
                return self.send_json(run, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/documents/save", parsed.path)
            if match:
                book_id = match.group(1)
                started = time.perf_counter()
                try:
                    result = self.server.documents.save(
                        book_id, str(body.get("path", "")), body.get("content"),
                        request_id=key, actor="author",
                        expected_sha256=body.get("expected_sha256") or None,
                        note=str(body.get("note", "")),
                    )
                finally:
                    try:
                        self.server.perf.record(
                            "documents.save", (time.perf_counter() - started) * 1000.0,
                            book_id=book_id, metadata={"source": "manual"},
                        )
                    except Exception:
                        pass
                return self.send_json(result)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/documents/restore", parsed.path)
            if match:
                result = self.server.documents.restore(
                    match.group(1), str(body.get("path", "")), str(body.get("version_id", "")),
                    request_id=key, actor="author", note=str(body.get("note", "")),
                )
                return self.send_json(result)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/documents/impact", parsed.path)
            if match:
                book_id = match.group(1)
                path = str(body.get("path", ""))
                try:
                    current = self.server.documents.get_document(book_id, path)["content"]
                except NotFoundError:
                    current = ""
                result = self.server.documents.impact(book_id, path, current, body.get("content"))
                return self.send_json(result)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/global-reviews", parsed.path)
            if match:
                review = self.server.global_review_service.start(
                    match.group(1), request_id=key, instructions=str(body.get("instructions", ""))
                )
                return self.send_json(review, 201)
            match = re.fullmatch(r"/api/pipeline/global-reviews/([A-Za-z0-9-]+)/execute", parsed.path)
            if match:
                review = self.server.global_review_service.get(match.group(1))
                if review["status"] != "queued":
                    raise ConflictError("只有 queued 的全局审稿可以启动，不会自动重跑")
                self.server.writing_executor.submit(self.server._execute_global_review, review["id"])
                return self.send_json({"id": review["id"], "accepted": True, "state": "queued"}, 202)
            match = re.fullmatch(r"/api/pipeline/global-reviews/([A-Za-z0-9-]+)/cancel", parsed.path)
            if match:
                return self.send_json(self.server.global_review_service.cancel(match.group(1)))
            match = re.fullmatch(r"/api/pipeline/global-reviews/([A-Za-z0-9-]+)/to-revision", parsed.path)
            if match:
                run = self.server.global_review_service.to_revision(
                    match.group(1), body.get("issue_index"), request_id=key,
                    writing_service=self.server.writing_service,
                )
                return self.send_json(run, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/supervisors", parsed.path)
            if match:
                session = self.server.supervisor_service.start(
                    match.group(1), request_id=key,
                    max_batches=body.get("max_batches", 3),
                    max_chapters=body.get("max_chapters", 9),
                    interval_seconds=body.get("interval_seconds", 5),
                    backoff_seconds=body.get("backoff_seconds", 30),
                )
                return self.send_json(session, 201)
            match = re.fullmatch(r"/api/pipeline/supervisors/([A-Za-z0-9-]+)/(pause|resume|cancel)", parsed.path)
            if match:
                method = getattr(self.server.supervisor_service, match.group(2))
                return self.send_json(method(match.group(1)))
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/continue-authorizations", parsed.path)
            if match:
                auth = ContinueAuthorizationService(self.server.store).grant(
                    book_id=match.group(1), granted_by="author", delegate="dev-agent",
                    max_total_chapters=int(body.get("max_total_chapters", 10)),
                    max_batch_chapters=int(body.get("max_batch_chapters", 3)),
                    expires_at=body.get("expires_at"),
                    conditions=body.get("conditions"), request_id=key,
                )
                return self.send_json(auth, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/release-profile/generate", parsed.path)
            if match:
                started = time.perf_counter()
                profile = self.server.release_profile_service.generate(match.group(1), request_id=key)
                try:
                    self.server.workspace_integrity.capture(match.group(1), reason="after-release-profile")
                except Exception:
                    pass
                self._record_perf("release_profile.generate", started, book_id=match.group(1))
                return self.send_json(profile, 201)
            match = re.fullmatch(r"/api/pipeline/release-profiles/([A-Za-z0-9-]+)/confirm", parsed.path)
            if match:
                profile = self.server.release_profile_service.confirm(match.group(1), request_id=key, confirmed_by="author")
                return self.send_json(profile)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/prepare", parsed.path)
            if match:
                started = time.perf_counter()
                operation = self.server.publication_bridge.prepare_book(match.group(1), request_id=key)
                self._record_perf("publisher.prepare", started, book_id=match.group(1))
                return self.send_json(operation, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/create", parsed.path)
            if match:
                started = time.perf_counter()
                operation = self.server.publication_bridge.create_book(
                    match.group(1), confirmation=str(body.get("confirmation", "")), request_id=key
                )
                self._record_perf("publisher.create", started, book_id=match.group(1))
                return self.send_json(operation, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/plan", parsed.path)
            if match:
                started = time.perf_counter()
                operation = self.server.publication_bridge.plan_book(
                    match.group(1), volume=body.get("volume") or None,
                    start=int(body.get("start", 1)), end=int(body.get("end", 10)), request_id=key,
                )
                self._record_perf("publisher.plan", started, book_id=match.group(1))
                return self.send_json(operation, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/batch", parsed.path)
            if match:
                started = time.perf_counter()
                chapters = body.get("chapters")
                if not isinstance(chapters, list) or not all(type(n) is int for n in chapters):
                    raise ValidationError("chapters 必须是整数数组")
                operation = self.server.publication_bridge.submit_batch(
                    match.group(1), plan_id=str(body.get("plan_id", "")), chapters=chapters,
                    confirmation=str(body.get("confirmation", "")), request_id=key,
                )
                self._record_perf("publisher.batch", started, book_id=match.group(1))
                return self.send_json(operation, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/verify-author", parsed.path)
            if match:
                started = time.perf_counter()
                operation = self.server.author_preview_verifier.verify(match.group(1), request_id=key)
                self._record_perf("publisher.verify_author", started, book_id=match.group(1))
                return self.send_json(operation, 200)
            match = re.fullmatch(r"/api/pipeline/publisher-operations/([A-Za-z0-9-]+)/refresh", parsed.path)
            if match:
                operation = self.server.publication_bridge.refresh_operation(match.group(1))
                return self.send_json(operation)
            match = re.fullmatch(r"/api/pipeline/release-profiles/([A-Za-z0-9-]+)/draft", parsed.path)
            if match:
                profile = self.server.release_profile_service.update_draft(
                    match.group(1), fields=body.get("fields"), cover_prompt=str(body.get("cover_prompt", "")), request_id=key
                )
                return self.send_json(profile)
            return self.send_json({"error": "not found"}, 404)
        except Exception as exc:
            if not isinstance(exc, PipelineError):
                import sys
                print(f"pipeline API error: {type(exc).__name__}", file=sys.stderr)
            return self._send_error(exc)


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    db_path: pathlib.Path | str | None = None,
    web_dir: pathlib.Path | None = None,
    quiet: bool = False,
    proposal_generator=None,
    writing_service=None,
    writing_gate=None,
    release_profile_service=None,
    publication_bridge=None,
    environment_service=None,
    setup_manager=None,
    market_context_provider=None,
    author_preview_verifier=None,
    workspace_integrity=None,
    remote_root: pathlib.Path | str | None = None,
    document_service=None,
    global_review_service=None,
    supervisor_service=None,
    book_lock_service=None,
    book_admin_service=None,
    logger=None,
    perf=None,
    publisher_installer=None,
    publisher_runtime=None,
    settings_service=None,
    market_workbench_service=None,
) -> PipelineHTTPServer:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("笔阵 MVP 仅允许监听本机回环地址")
    static = pathlib.Path(web_dir or DEFAULT_WEB_DIR)
    if not (static / "index.html").is_file():
        raise ValueError(f"P0 界面目录缺少 index.html：{static}")
    snapshot = load_project_snapshot()
    remote_policy = None
    if remote_root is not None:
        remote_dir = pathlib.Path(remote_root).expanduser().resolve()
        remote_policy = RemoteAccessPolicy(remote_dir)
        if db_path is None:
            db_path = remote_dir / ".penzhen" / "pipeline.db"
        db_path = pathlib.Path(db_path).resolve()
        remote_policy.inside(db_path, "远程数据库")
        # A remote process must never silently inherit the author's gateway key.
        model_config = pathlib.Path(os.environ.get("PEN_PIPELINE_MODEL_CONFIG") or remote_dir / ".penzhen" / "model-config.json").resolve()
        remote_policy.inside(model_config, "远程模型配置")
        os.environ["PEN_PIPELINE_MODEL_CONFIG"] = str(model_config)
        os.environ["PLATFORM_REPORT_DIR"] = str(remote_dir / "市场资料")
    store = PipelineStore(db_path)
    if remote_policy:
        for existing in store.list_books():
            remote_policy.ensure_existing_book(existing["directory"])
    return PipelineHTTPServer(
        (host, port), store, snapshot, static, quiet=quiet, proposal_generator=proposal_generator,
        writing_service=writing_service, writing_gate=writing_gate,
        release_profile_service=release_profile_service,
        publication_bridge=publication_bridge,
        environment_service=environment_service, setup_manager=setup_manager,
        market_context_provider=market_context_provider,
        author_preview_verifier=author_preview_verifier,
        workspace_integrity=workspace_integrity,
        remote_policy=remote_policy,
        document_service=document_service,
        global_review_service=global_review_service,
        supervisor_service=supervisor_service,
        book_lock_service=book_lock_service,
        book_admin_service=book_admin_service,
        logger=logger,
        perf=perf,
        publisher_installer=publisher_installer,
        publisher_runtime=publisher_runtime,
        settings_service=settings_service,
        market_workbench_service=market_workbench_service,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动笔阵 MVP P0 只读工作台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PEN_PIPELINE_PORT", DEFAULT_PORT)))
    parser.add_argument("--database", default=os.environ.get("PEN_PIPELINE_DB"))
    parser.add_argument("--remote-root", default=os.environ.get("PEN_PIPELINE_REMOTE_ROOT"))
    args = parser.parse_args(argv)
    server = create_server(host=args.host, port=args.port, db_path=args.database, remote_root=args.remote_root)
    print(f"笔阵 MVP P0 只读工作台：http://{args.host}:{server.server_port}/")
    print("本阶段只读；真实平台动作未开放。按 Ctrl+C 停止。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
