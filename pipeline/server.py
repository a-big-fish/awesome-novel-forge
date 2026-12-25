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
import time
import difflib
from itertools import zip_longest
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import __version__
from .errors import AuthorizationError, ConflictError, NotFoundError, PipelineError, ValidationError
from .environment import EnvironmentService, SetupActionManager
from .error_catalog import CATALOG
from .authorizations import ContinueAuthorizationService
from .author_verify import AuthorPreviewVerifier
from .console import read_console
from .gates import project_writing_gate
from .market_context import ReportMarketContextProvider, market_report_library
from .metrics import RequestMetrics, metrics_report
from .proposals import CodexProposalGenerator, ProposalGenerationError, ProposalService
from .publishing import PublishingBridge
from .publisher_http import HttpPublisherGateway
from .release_profiles import ReleaseProfileNotDue, ReleaseProfileService
from .remote_access import RemoteAccessPolicy
from .skills_pin import PinnedSkillSnapshot, load_project_snapshot
from .status import CURRENT_PHASE, FEATURE_STATE, PHASES
from .store import PipelineStore, ROOT, canonical_json, now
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
    ):
        self.store = store
        self.remote_policy = remote_policy
        self.metrics = RequestMetrics()
        self.snapshot = snapshot
        self.quiet = quiet
        self.web_dir = web_dir
        self.session_token = secrets.token_urlsafe(32)
        generator = proposal_generator or CodexProposalGenerator(
            artifact_root=pathlib.Path(store.path).parent / "pipeline-artifacts" / "proposals"
        )
        self.proposal_service = ProposalService(store, generator)
        self.writing_service = writing_service or WritingRunService(
            store, snapshot, artifact_root=pathlib.Path(store.path).parent / "pipeline-artifacts" / "writing",
            codex_home=pathlib.Path(store.path).parent / "pipeline-codex-home",
        )
        self.writing_gate = writing_gate
        self.release_profile_service = release_profile_service or ReleaseProfileService(
            store, snapshot, artifact_root=pathlib.Path(store.path).parent / "pipeline-artifacts" / "release-profile",
            codex_home=pathlib.Path(store.path).parent / "pipeline-codex-home",
        )
        self.writing_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="penzhen-writer")
        self.publication_bridge = publication_bridge or PublishingBridge(store, HttpPublisherGateway())
        self.environment_service = environment_service or EnvironmentService()
        self.setup_manager = setup_manager or SetupActionManager(self.environment_service, snapshot)
        self.market_context_provider = market_context_provider or ReportMarketContextProvider()
        self.author_preview_verifier = author_preview_verifier or AuthorPreviewVerifier(
            store, self.publication_bridge.gateway, publisher_dir=self.environment_service.publisher_dir,
            artifact_root=pathlib.Path(store.path).parent / "pipeline-artifacts" / "publishing",
        )
        self.workspace_integrity = workspace_integrity or WorkspaceIntegrity(
            store, snapshot_root=pathlib.Path(store.path).parent / "workspace-snapshots"
        )
        super().__init__(
            address,
            lambda *args, **kwargs: PipelineRequestHandler(
                *args, directory=str(web_dir), **kwargs
            ),
        )

    def server_close(self) -> None:
        self.writing_executor.shutdown(wait=False, cancel_futures=True)
        super().server_close()


class PipelineRequestHandler(SimpleHTTPRequestHandler):
    server: PipelineHTTPServer

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(fmt, *args)

    def parse_request(self) -> bool:
        result = super().parse_request()
        if result:
            self._metrics_started = time.perf_counter()
        return result

    def log_request(self, code="-", size="-") -> None:
        try:
            path = getattr(self, "path", "")
            if path.startswith("/api/pipeline/") and hasattr(self, "_metrics_started"):
                status = int(code) if str(code).isdigit() else 500
                self.server.metrics.record(self.command, path, status, time.perf_counter() - self._metrics_started)
        except Exception:
            pass
        super().log_request(code, size)

    def end_headers(self) -> None:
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
        integrity = {"status": "in_progress", "note": "写作任务进行中，完成后会自动建立文件快照"} if active else self.server.workspace_integrity.check(book_id)
        book = self.server.store.get_book(book_id)
        return {
            "book": book,
            "proposals": rows,
            "latest_proposal": rows[0] if rows else None,
            "writing_runs": self.server.writing_service.list_for_book(book_id),
            "release_profile": self.server.release_profile_service.existing(book_id),
            "integrity": integrity,
        }

    def _execute_and_gate(self, run_id: str) -> None:
        try:
            result = self.server.writing_service.execute(run_id)
            if result["status"] == "awaiting_gate":
                gate = self.server.writing_gate or project_writing_gate(self.server.store, self.server.snapshot)
                gate.evaluate(run_id)
            try:
                final = self.server.writing_service.get(run_id)
                self.server.workspace_integrity.capture(final["book_id"], reason="after-writing:" + run_id + ":" + final["status"])
            except Exception:
                pass
        except Exception:
            import sys
            print("pipeline writing worker error", file=sys.stderr)

    def _send_error(self, exc: Exception) -> None:
        if isinstance(exc, (ValidationError, AuthorizationError, ConflictError, NotFoundError)):
            status = 400 if isinstance(exc, ValidationError) else 403 if isinstance(exc, AuthorizationError) else 409 if isinstance(exc, ConflictError) else 404
            return self.send_json({"error": str(exc), "code": exc.code}, status)
        if isinstance(exc, (ProposalGenerationError, PipelineError)):
            return self.send_json({"error": str(exc), "code": getattr(exc, "code", "E_PROPOSAL_GENERATION")}, 502)
        return self.send_json({"error": "本地服务内部错误；请查看服务终端日志", "code": "E_INTERNAL"}, 500)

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
                if run["mode"] == "drafting":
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
            return self.send_json(self.server.setup_manager.environment.readiness(self.server.snapshot))
        if parsed.path == "/api/pipeline/error-catalog":
            return self.send_json({"entries": CATALOG})
        if parsed.path == "/api/pipeline/market/reference":
            reference = self.server.market_context_provider.latest()
            return self.send_json({"available": reference is not None, "reference": reference})
        if parsed.path == "/api/pipeline/market/reports":
            return self.send_json({"reports": market_report_library()})
        if parsed.path == "/api/pipeline/market/legacy-state":
            if self.server.remote_policy:
                return self._send_error(AuthorizationError("远程实例不提供市场生成代理"))
            try:
                with urllib.request.urlopen("http://127.0.0.1:8642/api/market", timeout=4) as response:
                    old = json.loads(response.read().decode("utf-8"))
                jobs = [{k: job.get(k) for k in ("id", "status", "phase", "activity", "error")} for job in old.get("jobs", [])[:10]]
                return self.send_json({"jobs": jobs, "available": True})
            except Exception:
                return self.send_json({"jobs": [], "available": False, "error": "旧市场工作台 8642 未运行"}, 503)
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
                job = self.server.setup_manager.start(str(body.get("action", "")), request_id=key)
                return self.send_json(job, 202)
            if parsed.path == "/api/pipeline/market/generate":
                if self.server.remote_policy:
                    raise AuthorizationError("远程实例不提供市场生成代理")
                try:
                    request = urllib.request.Request("http://127.0.0.1:8642/api/market/generate", data=b"{}",
                                                      headers={"Content-Type": "application/json"}, method="POST")
                    with urllib.request.urlopen(request, timeout=10) as response:
                        result = json.loads(response.read().decode("utf-8"))
                    return self.send_json(result, 202)
                except Exception as exc:
                    raise ConflictError("旧市场工作台（127.0.0.1:8642）不可用；未在新的工作台重造采集器") from exc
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
                    raise ValidationError("书名不能为空")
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
                market_reference = None
                if body.get("use_market_reference") is True:
                    market_reference = self.server.market_context_provider.latest()
                    if market_reference is None:
                        raise ValidationError("当前没有可用的现状分析结论，请取消选择或先生成最新报告")
                proposal = self.server.proposal_service.generate(
                    match.group(1), idea=str(body.get("idea", "")), request_id=key,
                    market_intel_ref=market_reference,
                )
                return self.send_json(proposal, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/proposals/revise", parsed.path)
            if match:
                proposal = self.server.proposal_service.revise(
                    match.group(1), instruction=str(body.get("instruction", "")), request_id=key,
                    field_edits=body.get("field_edits") if isinstance(body.get("field_edits"), list) else [],
                )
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
                run = self.server.writing_service.continue_next(match.group(1), request_id=key)
                return self.send_json(run, 201)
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
                profile = self.server.release_profile_service.generate(match.group(1), request_id=key)
                try:
                    self.server.workspace_integrity.capture(match.group(1), reason="after-release-profile")
                except Exception:
                    pass
                return self.send_json(profile, 201)
            match = re.fullmatch(r"/api/pipeline/release-profiles/([A-Za-z0-9-]+)/confirm", parsed.path)
            if match:
                profile = self.server.release_profile_service.confirm(match.group(1), request_id=key, confirmed_by="author")
                return self.send_json(profile)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/prepare", parsed.path)
            if match:
                operation = self.server.publication_bridge.prepare_book(match.group(1), request_id=key)
                return self.send_json(operation, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/create", parsed.path)
            if match:
                operation = self.server.publication_bridge.create_book(
                    match.group(1), confirmation=str(body.get("confirmation", "")), request_id=key
                )
                return self.send_json(operation, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/plan", parsed.path)
            if match:
                operation = self.server.publication_bridge.plan_book(
                    match.group(1), volume=body.get("volume") or None,
                    start=int(body.get("start", 1)), end=int(body.get("end", 10)), request_id=key,
                )
                return self.send_json(operation, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/batch", parsed.path)
            if match:
                chapters = body.get("chapters")
                if not isinstance(chapters, list) or not all(type(n) is int for n in chapters):
                    raise ValidationError("chapters 必须是整数数组")
                operation = self.server.publication_bridge.submit_batch(
                    match.group(1), plan_id=str(body.get("plan_id", "")), chapters=chapters,
                    confirmation=str(body.get("confirmation", "")), request_id=key,
                )
                return self.send_json(operation, 201)
            match = re.fullmatch(r"/api/pipeline/books/([A-Za-z0-9-]+)/publisher/verify-author", parsed.path)
            if match:
                operation = self.server.author_preview_verifier.verify(match.group(1), request_id=key)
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
