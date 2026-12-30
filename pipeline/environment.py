"""启动准备：环境检测、可审计的一键安装/启动任务与模型网关配置。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from .codex_runtime import DEFAULT_CONFIG, load_codex_runtime
from .errors import ConflictError, NotFoundError, ValidationError
from .publisher_http import HttpPublisherGateway
from .publisher_setup import GITHUB_URL, PublisherInstaller, PublisherRuntime
from .process_utils import terminate_process_tree
from .store import ROOT, now

MIN_NODE_MAJOR = 18
CODEX_PACKAGE = os.environ.get("PEN_CODEX_NPM_SPEC", "@openai/codex@0.177.3")
SETUP_EXECUTOR = "环境配置"
_setup_context = threading.local()

# 环境任务资源组：同组互斥，不同组可并行；未列出的动作以动作名自身为资源。
RESOURCE_GROUPS = {
    "install_node": "node",
    "install_codex": "node",
    "download_publisher": "publisher_repo",
    "install_publisher_env": "publisher_repo",
    "start_publisher_service": "publisher_process",
    "stop_publisher_service": "publisher_process",
    "start_browser": "browser",
    "check_login": "browser",
}


class SetupCancelled(Exception):
    pass


def _which(name: str) -> str | None:
    value = os.environ.get("NODE_BIN") if name == "node" else None
    return value if value and Path(value).is_file() else shutil.which(name)


def _run(args: list[str], *, cwd: Path | None = None, timeout: float = 120, env: dict | None = None):
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(args, cwd=str(cwd) if cwd else None, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env, **kwargs)
    manager = getattr(_setup_context, "manager", None); job_id = getattr(_setup_context, "job_id", None)
    if manager and job_id:
        with manager.lock: manager.processes[job_id] = proc
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            terminate_process_tree(proc)
            proc.communicate()
            raise RuntimeError("环境命令超时，已终止对应子进程树")
        if manager and job_id and manager.cancel_events[job_id].is_set(): raise SetupCancelled()
        return SimpleNamespace(returncode=proc.returncode, stdout=out, stderr=err)
    finally:
        if manager and job_id:
            with manager.lock: manager.processes.pop(job_id, None)


def _tail(text: str, limit: int = 1600) -> str:
    return (text or "").strip()[-limit:]


class EnvironmentService:
    def __init__(self, *, root: Path | None = None, publisher_dir: Path | None = None,
                 publisher_url: str = "http://127.0.0.1:8770", cdp_url: str = "http://127.0.0.1:9222",
                 config_path: Path | None = None, publisher_installer=None, publisher_runtime=None):
        self.root = Path(root or ROOT)
        self.publisher_dir = Path(publisher_dir or os.environ.get("FANQIE_PUBLISHER_DIR") or self.root.parent / "fanqie-auto-publish")
        self.publisher_url = publisher_url.rstrip("/")
        self.cdp_url = cdp_url.rstrip("/")
        self.config_path = Path(os.environ.get("PEN_PIPELINE_MODEL_CONFIG") or config_path or DEFAULT_CONFIG)
        self.publisher_installer = publisher_installer or PublisherInstaller(self.root, self.publisher_dir)
        self.publisher_runtime = publisher_runtime or PublisherRuntime(self.root, self.publisher_dir)
        self._component_cache: dict[str, tuple[float, Any]] = {}
        self._component_cache_lock = threading.Lock()
        self.actions = {
            "install_node": "安装 Node.js LTS（winget）",
            "install_codex": f"安装 Codex CLI（{CODEX_PACKAGE}）",
            "download_publisher": "下载发布器仓库（GitHub）",
            "install_publisher_env": "初始化发布器 Python 环境",
            "start_publisher_service": "启动发布器工作台（8770）",
            "stop_publisher_service": "停止发布器工作台",
            "start_browser": "启动专用 Chrome（9222）",
            "check_login": "检查发布器登录状态",
        }

    def _cached_component(self, key: str, ttl: float, builder):
        current = time.monotonic()
        with self._component_cache_lock:
            cached = self._component_cache.get(key)
            if cached is not None and current - cached[0] < ttl:
                return cached[1]
        value = builder()
        with self._component_cache_lock:
            self._component_cache[key] = (current, value)
        return value

    def invalidate_readiness_cache(self) -> None:
        with self._component_cache_lock:
            self._component_cache.clear()

    def _python_component(self) -> dict[str, Any]:
        good = sys.version_info >= (3, 11)
        return {"id": "python", "title": "Python 3.11+", "group": "core", "ready": good,
                "detail": f"当前 {sys.executable} · {sys.version.split()[0]}", "action": None,
                "blocking": not good, "why": "运行笔阵本地服务、Gate 与发布器桥接；低于 3.11 请重装。"}

    def _node_component(self) -> dict[str, Any]:
        path = _which("node")
        version = None
        good = False
        if path:
            try:
                version = _tail(_run([path, "--version"], timeout=8).stdout)
                match = re.search(r"v?(\d+)", version)
                good = bool(match and int(match.group(1)) >= MIN_NODE_MAJOR)
            except (OSError, subprocess.SubprocessError):
                pass
        return {"id": "node", "title": "Node.js 18+", "group": "core", "ready": good,
                "detail": f"{version} · {path}" if path else "未在 PATH 找到 node",
                "action": None if good else "install_node", "blocking": not good,
                "why": "真实写作/规划的 Gate 需要固定技能的 tracking_commit.js。"}

    def _codex_component(self) -> dict[str, Any]:
        path = shutil.which("codex")
        version = None
        good = False
        if path:
            try:
                version = _tail(_run([path, "--version"], timeout=8).stdout)
                good = bool(version)
            except (OSError, subprocess.SubprocessError):
                pass
        return {"id": "codex", "title": "Codex CLI", "group": "core", "ready": good,
                "detail": f"{version} · {path}" if path else "未在 PATH 找到 codex；模型生成不会改为 Claude 或其他 CLI",
                "action": None if good else "install_codex", "blocking": not good,
                "why": "开书建议、规划/正文/改稿、story-publish 的唯一生成执行器；已测试版本 0.177.3。"}

    def _model_component(self) -> dict[str, Any]:
        ready, detail, extra = False, f"未找到配置文件 {self.config_path.name}", {}
        try:
            runtime = load_codex_runtime(self.config_path)
            runtime.validate_enforced()
            ready = True
            detail = f"已启用项目网关 · 模型 {runtime.model_name} · 启动前强制 --ignore-user-config/--model/provider 参数"
            extra = {"model": runtime.model_name}
        except ValidationError as exc:
            detail = str(exc)
        return {"id": "model", "title": "模型网关配置", "group": "core", "ready": ready,
                "detail": detail, "action": None, "configure": "model", "blocking": not ready,
                "why": "用 API Key 连接项目模型；不会自动使用官方 ChatGPT 账号，密钥只保存在本机配置。"}

    def _skill_component(self, snapshot) -> dict[str, Any]:
        try:
            # load_project_snapshot 已在构造时校验；这里重新从磁盘验明固定在 vendor 树。
            from .skills_pin import verify_snapshot
            verify_snapshot(self.root / "vendor" / "oh-story-personal-dev")
            manifest = snapshot.manifest
            ready, detail = True, (
                f"{manifest['display_name']} · 声明版本 {manifest['declared_version']} · "
                f"提交 {manifest['source']['commit'][:7]} · {manifest['file_count']} 文件完整性通过（非上游原版）"
            )
        except Exception as exc:
            ready, detail = False, f"固定技能完整性失败：{exc}"
        return {"id": "skill", "title": "固定个人写作技能", "group": "core", "ready": ready, "detail": detail,
                "action": None, "blocking": not ready, "why": "随仓库提供，不下载、不自动跟随上游；损坏时请恢复固定快照。"}

    def _publisher_repo_component(self) -> dict[str, Any]:
        try:
            status = self.publisher_installer.status()
        except Exception as exc:
            status = {"installed": False, "state": "unknown", "version": None,
                      "github_url": GITHUB_URL, "detail": f"发布器状态检查失败：{exc}"}
        installed = bool(status.get("installed"))
        detail = (f"状态 {status.get('state')} · 版本 {status.get('version') or '未知'} · "
                  f"GitHub {status.get('github_url') or GITHUB_URL}")
        return {"id": "publisher_repo", "title": "发布器仓库", "group": "publisher", "ready": installed,
                "detail": detail, "action": None if installed else "download_publisher",
                "blocking": not installed,
                "why": "发布工作台需要相邻发布器仓库；写作 Gate 不再依赖发布器解析器，未安装不影响写作。"}

    def _publisher_env_component(self) -> dict[str, Any]:
        try:
            installed = bool(self.publisher_installer.status().get("installed"))
        except Exception:
            installed = False
        if not installed:
            return {"id": "publisher_env", "title": "发布器项目及 Python 环境", "group": "publisher",
                    "ready": False, "detail": "发布器仓库尚未下载；请先下载发布器仓库",
                    "action": "download_publisher", "blocking": True,
                    "why": "开书/发布需要发布器的 FastAPI、Playwright 依赖；写作 Gate 不再依赖发布器解析器。"}
        py = self.publisher_dir / ".venv" / "Scripts" / "python.exe"
        detail = f"项目目录 {self.publisher_dir} · venv {py}"
        good = py.is_file() and self.publisher_dir.is_dir()
        if good:
            try:
                r = _run([str(py), "-c", "import fanqie.parser, fastapi, playwright, markdown_it"], cwd=self.publisher_dir, timeout=15)
                if r.returncode != 0:
                    good = False; detail = f"发布器依赖不完整：{_tail(r.stderr, 400)}"
                else:
                    detail += " · parser / FastAPI / Playwright 依赖可导入"
            except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
                good = False; detail = f"发布器依赖检查失败：{exc}"
        return {"id": "publisher_env", "title": "发布器项目及 Python 环境", "group": "publisher", "ready": good, "detail": detail,
                "action": None if good else "install_publisher_env", "blocking": not good,
                "why": "开书/发布需要发布器的 FastAPI、Playwright 依赖；写作 Gate 不再依赖发布器解析器。"}

    def _http_json(self, url: str, timeout: float = 1.2) -> dict[str, Any] | None:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception:
            return None

    def _publisher_bootstrap_url(self, port: int) -> str:
        """按实际端口构造健康检查地址，避免自定义端口仍探测 8770。"""
        parsed = urlsplit(self.publisher_url)
        scheme = parsed.scheme or "http"
        host = parsed.hostname or "127.0.0.1"
        return f"{scheme}://{host}:{int(port)}/api/bootstrap"

    def _platform_components(self) -> list[dict[str, Any]]:
        boot = self._http_json(self.publisher_url + "/api/bootstrap")
        caps = (boot or {}).get("capabilities") or {}
        service = {"id": "publisher_service", "title": "发布器本地工作台", "group": "platform", "ready": bool(boot),
                   "detail": f"在线 {self.publisher_url} · v{boot.get('version')}" if boot else f"{self.publisher_url} 未运行",
                   "action": None if boot else "start_publisher_service", "blocking": not bool(boot),
                   "why": "平台开书、完本计划、批量提交和回执的受控执行方；新 UI 不绕过它。"}
        if boot and not caps.get("persistent_idempotency"):
            service.update(ready=False, blocking=True,
                           detail="发布器在线但未声明 persistent_idempotency；可能是旧进程，停止后启动新代码。")
        browser_json = self._http_json(self.cdp_url + "/json/version", 0.6)
        browser = {"id": "browser", "title": "专用 Chrome / CDP 9222", "group": "platform", "ready": bool(browser_json),
                   "detail": f"{browser_json.get('Browser', 'Chrome')} 已连接" if browser_json else "CDP 未连接；只校验本工具专用 Chrome",
                   "action": "start_browser" if self.publisher_dir.joinpath(".venv", "Scripts", "python.exe").is_file() else None,
                   "blocking": not bool(browser_json), "why": "发布器经专用 Chrome 操作平台，复用其已登录会话。"}
        connection = self._http_json(self.publisher_url + "/api/connection") if boot else None
        if connection and connection.get("connected") and connection.get("login") == "LOGGED_IN":
            login = {"id": "login", "title": "番茄作者端登录", "group": "platform", "ready": True,
                     "detail": f"已登录 · 账号 {connection.get('account_name') or '已连接'}", "action": None,
                     "blocking": False, "why": "真实开书与发布需要作者本人登录；平台验证码由用户完成。"}
        else:
            login = {"id": "login", "title": "番茄作者端登录", "group": "platform", "ready": False,
                     "detail": "尚未确认登录；请启动专用 Chrome 并在弹出窗口由作者本人登录" if boot else "先启动发布器服务与专用 Chrome",
                     "action": "check_login" if boot and browser_json else None, "blocking": True,
                     "why": "平台本人登录不可由安装脚本或模型代填；登录后点检查。"}
        return [service, browser, login]

    def readiness(self, snapshot) -> dict[str, Any]:
        core_components = [
            self._python_component(),
            self._cached_component("node", 30.0, self._node_component),
            self._cached_component("codex", 30.0, self._codex_component),
            self._model_component(),
            self._cached_component("skill", 30.0, lambda: self._skill_component(snapshot)),
        ]
        publisher_repo = self._cached_component("publisher_repo", 5.0, self._publisher_repo_component)
        publisher_env = self._cached_component("publisher_env", 30.0, self._publisher_env_component)
        components = core_components + [publisher_repo, publisher_env]
        core_ready = all(c["ready"] for c in core_components)
        if publisher_env["ready"]:
            components += self._cached_component("platform", 1.0, self._platform_components)
        else:
            components += [
                {"id": "publisher_service", "title": "发布器本地工作台", "group": "platform", "ready": False,
                 "detail": "先初始化发布器环境", "action": None, "blocking": True, "why": "依赖发布器 Python 环境。"},
                {"id": "browser", "title": "专用 Chrome / CDP 9222", "group": "platform", "ready": False,
                 "detail": "先初始化发布器环境", "action": None, "blocking": True, "why": "依赖发布器环境。"},
                {"id": "login", "title": "番茄作者端登录", "group": "platform", "ready": False,
                 "detail": "先启动发布器和专用 Chrome", "action": None, "blocking": True, "why": "需要作者本人登录。"},
            ]
        platform_ready = core_ready and all(c["ready"] for c in components if c["group"] == "platform")
        publish_ready = core_ready and all(c["ready"] for c in components if c["group"] != "core")
        model_cfg = {"path": str(self.config_path), "has_key": False, "base_url": "", "model": ""}
        try:
            runtime = load_codex_runtime(self.config_path)
            model_cfg.update({"has_key": True, "base_url": runtime.base_url if hasattr(runtime, "base_url") else "",
                              "model": runtime.model_name or ""})
            if not model_cfg["base_url"]:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                model_cfg["base_url"] = str(raw.get("BASEURL", ""))
        except (ValidationError, OSError, json.JSONDecodeError):
            pass
        return {
            "core_ready": core_ready, "platform_ready": publish_ready,
            "message": "全部环境就绪，写作可用，发布按书选择启用。" if publish_ready else
                       ("写作环境已就绪；平台发布还差在线/登录项。" if core_ready else "还有核心环境未就绪，当前不能可靠调用真实生成。"),
            "components": components, "actions": self.actions,
            "model_config": model_cfg,
            "modules": [
                {"id": "investigate", "title": "调查 · 可选后置", "group": "module", "ready": False,
                 "detail": "未安装、未启用。当前不调用、不修改、不等待市场模块；写作不需要市场报告。",
                 "why": "保留 MarketIntelProvider 契约，未来可独立加装；不会把调查作为写作前置。"},
                {"id": "writing", "title": "写作 · 核心模块", "group": "module", "ready": core_ready,
                 "detail": "规划/正文/Gate/审阅可用；不依赖调查，也不依赖发布器。" if core_ready else "核心依赖未就绪。",
                 "why": "固定技能、版本、授权和本地稿件核验是独立闭环；十章停点前不会触发平台动作。"},
                {"id": "publish", "title": "发布 · 按书可选", "group": "module", "ready": publish_ready,
                 "detail": "环境可用；但每本新书默认“仅写作”，必须在书桌选择允许或在发布页显式启用。" if publish_ready else "发布器/浏览器/登录还未就绪；不影响写作。",
                 "why": "发布模块可对某本书不启用；关闭时相关后端接口直接拒绝。平台动作仍需人工确认。"},
            ],
        }

    def configure_model_gateway(self, *, base_url: str, model: str, api_key: str = "") -> dict[str, Any]:
        base_url = (base_url or "").strip().rstrip("/"); model = (model or "").strip(); key = (api_key or "").strip()
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValidationError("模型 BASEURL 必须是 http/https 地址")
        if not model or len(model) > 200:
            raise ValidationError("模型名称不能为空且不超过 200 字符")
        try:
            value = json.loads(self.config_path.read_text(encoding="utf-8")) if self.config_path.is_file() else {}
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationError("现有模型配置无法读取，未覆盖") from exc
        if not isinstance(value, dict): raise ValidationError("现有模型配置格式无效，未覆盖")
        if key:
            value["APIKEY"] = key
        elif not str(value.get("APIKEY", "")).strip():
            raise ValidationError("首次配置必须填写模型 API Key")
        value.update({"USE_LOCAL_CODEX": False, "BASEURL": base_url, "MODELNAME": model})
        models = value.get("MODELS")
        if not isinstance(models, list): models = []
        if not any((m.get("name") if isinstance(m, dict) else m) == model for m in models):
            models.append({"name": model, "context_1m": False})
        models = [m for m in models if (m.get("name") if isinstance(m, dict) else m) == model] + [
            m for m in models if (m.get("name") if isinstance(m, dict) else m) != model
        ]
        value["MODELS"] = models
        temp = self.config_path.with_name(self.config_path.name + ".setup.tmp")
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
            runtime = load_codex_runtime(temp)
            runtime.validate_enforced()
            temp.replace(self.config_path)
        finally:
            if temp.exists(): temp.unlink()
        return {"ok": True, "model": runtime.model_name, "base_url": base_url, "api_key_updated": bool(key)}

    def list_models(self, *, base_url: str = "", api_key: str = "") -> dict[str, Any]:
        base = (base_url or "").strip().rstrip("/")
        if not base:
            try:
                value = json.loads(self.config_path.read_text(encoding="utf-8"))
                base = str(value.get("BASEURL", "")).strip().rstrip("/")
            except (OSError, json.JSONDecodeError):
                base = ""
        parsed = urlsplit(base)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValidationError("请先填写有效的 BASEURL")
        key = (api_key or "").strip()
        if not key:
            try:
                key = str(json.loads(self.config_path.read_text(encoding="utf-8")).get("APIKEY", "")).strip()
            except (OSError, json.JSONDecodeError):
                key = ""
        if not key:
            raise ValidationError("请先填写 API Key，或保存一份已有密钥的配置")
        request = urllib.request.Request(base + "/models", headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                raw = response.read(1_048_577)
        except urllib.error.HTTPError as exc:
            raise ValidationError(f"模型列表请求失败（HTTP {exc.code}）") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ValidationError(f"模型列表请求失败：{getattr(exc, 'reason', exc)}") from exc
        if len(raw) > 1_048_576:
            raise ValidationError("模型列表响应超过 1 MB，已拒绝")
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("模型列表接口没有返回有效 JSON") from exc
        rows = value.get("data") if isinstance(value, dict) else None
        models = []
        for item in rows if isinstance(rows, list) else []:
            name = str(item.get("id", "")).strip() if isinstance(item, dict) else ""
            if name and name not in models: models.append(name)
        if not models:
            raise ValidationError("模型列表为空，网关没有返回 data[].id")
        return {"models": models, "count": len(models), "endpoint": base + "/models"}


class SetupActionManager:
    """单进程内的安装/启动任务；按资源组互斥，不同资源可并行，不改系统凭据/不处理登录验证码。"""
    def __init__(self, environment: EnvironmentService, snapshot, *, logger=None, perf=None):
        self.environment, self.snapshot = environment, snapshot
        self.logger, self.perf = logger, perf
        self.jobs: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, str] = {}
        self.lock = threading.RLock()
        self.processes: dict[str, subprocess.Popen] = {}
        self.cancel_events: dict[str, threading.Event] = {}

    @staticmethod
    def resource_for(action: str) -> str:
        return RESOURCE_GROUPS.get(action, action)

    def get(self, job_id: str) -> dict[str, Any]:
        with self.lock:
            if job_id not in self.jobs: raise NotFoundError("环境任务不存在")
            return dict(self.jobs[job_id])

    def start(self, action: str, *, request_id: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if action not in self.environment.actions: raise ValidationError("未知环境动作")
        resource = self.resource_for(action)
        payload = dict(params or {})
        with self.lock:
            previous = self.keys.get(request_id)
            if previous: return dict(self.jobs[previous])
            active = next((j for j in self.jobs.values()
                           if j["state"] in {"queued", "running"} and j.get("resource") == resource), None)
            if active:
                raise ConflictError(f"环境任务正在执行：{active['label']}；同一资源（{resource}）请等它结束后再操作")
            job_id = f"setup-{len(self.jobs) + 1}-{int(time.time() * 1000)}"
            log_path = None
            if resource in {"publisher_repo", "publisher_process"}:
                root = getattr(self.environment, "root", None)
                if root is not None:
                    log_path = str(Path(root) / ".pipeline-runtime" / "setup-publisher.log")
            self.jobs[job_id] = {"id": job_id, "action": action, "label": self.environment.actions[action],
                                 "state": "queued", "progress": 2, "message": "已排队", "log": "",
                                 "created_at": now(), "resource": resource, "params": payload,
                                 "request_id": request_id, "log_path": log_path}
            self.cancel_events[job_id] = threading.Event()
            self.keys[request_id] = job_id
        threading.Thread(target=self._run, args=(job_id,), daemon=True, name="penzhen-setup").start()
        return self.get(job_id)

    def _update(self, job_id: str, **values: Any) -> None:
        with self.lock: self.jobs[job_id].update(values)

    def _current_job(self) -> dict[str, Any]:
        job_id = getattr(_setup_context, "job_id", None)
        if not job_id: raise RuntimeError("环境任务上下文缺失")
        with self.lock:
            if job_id not in self.jobs: raise NotFoundError("环境任务不存在")
            return self.jobs[job_id]

    def _current_params(self) -> dict[str, Any]:
        return dict(getattr(_setup_context, "params", None) or {})

    def _log(self, level: str, event: str, **fields: Any) -> None:
        if self.logger is None: return
        try:
            self.logger.log(level, event, **fields)
        except Exception:
            pass

    def _run(self, job_id: str) -> None:
        with self.lock:
            job = dict(self.jobs[job_id])
        action = job["action"]
        _setup_context.manager = self
        _setup_context.job_id = job_id
        _setup_context.params = dict(job.get("params") or {})
        started = time.perf_counter()
        final_state = "failed"
        try:
            self._update(job_id, state="running", progress=12, message="开始检查并执行…")
            self._log("info", "setup.action.started", job_id=job_id, action=action,
                      resource=job.get("resource"), request_id=job.get("request_id"))
            result = self._perform(action)
            self._update(job_id, state="succeeded", progress=100, message=result, finished_at=now())
            final_state = "succeeded"
            self._log("info", "setup.action.succeeded", job_id=job_id, action=action,
                      resource=job.get("resource"), request_id=job.get("request_id"))
        except Exception as exc:
            if self.cancel_events[job_id].is_set() or isinstance(exc, SetupCancelled):
                self._update(job_id, state="cancelled", progress=100, message="已终止；本任务启动的子进程树已清理", finished_at=now())
                final_state = "cancelled"
                self._log("warning", "setup.action.cancelled", job_id=job_id, action=action)
            else:
                self._update(job_id, state="failed", progress=100, message=f"失败：{exc}", finished_at=now())
                final_state = "failed"
                self._log("error", "setup.action.failed", job_id=job_id, action=action,
                          error=type(exc).__name__, detail=str(exc))
        finally:
            stuck = self.processes.pop(job_id, None)
            if stuck is not None and stuck.poll() is None:
                terminate_process_tree(stuck)
            try:
                self.environment.invalidate_readiness_cache()
            except Exception:
                pass
            if self.perf is not None:
                try:
                    self.perf.record("setup.action", (time.perf_counter() - started) * 1000.0,
                                     metadata={"action": action, "job_id": job_id, "state": final_state})
                except Exception:
                    pass
            for name in ("manager", "job_id", "params"):
                try: delattr(_setup_context, name)
                except AttributeError: pass

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self.lock:
            if job_id not in self.jobs: raise NotFoundError("环境任务不存在")
            job = self.jobs[job_id]
            if job["state"] not in {"queued", "running"}: return dict(job)
            self.cancel_events[job_id].set()
            proc = self.processes.get(job_id)
            if job["state"] == "queued": self._update(job_id, state="cancelled", progress=100, message="已取消排队", finished_at=now())
        if proc is not None:
            terminate_process_tree(proc)
            self._update(job_id, message="正在终止子进程树…")
        return self.get(job_id)

    def _perform(self, action: str) -> str:
        env = self.environment
        job = self._current_job()
        job_id = job["id"]
        params = self._current_params()
        if action == "install_node":
            winget = shutil.which("winget")
            if not winget: raise RuntimeError("未找到 winget；请从 nodejs.org 安装 Node.js 22 LTS")
            self._update(job_id, progress=25, message="正在通过 winget 安装 Node.js LTS…")
            r = _run([winget, "install", "--id", "OpenJS.NodeJS.LTS", "--exact", "--silent", "--accept-package-agreements", "--accept-source-agreements"], timeout=900)
            if r.returncode != 0: raise RuntimeError(_tail(r.stderr or r.stdout, 800))
            return "安装命令已完成；请重启笔阵服务后刷新检查"
        if action == "install_codex":
            npm = shutil.which("npm.cmd") or shutil.which("npm")
            if not npm: raise RuntimeError("未找到 npm；请先安装 Node.js，再安装 Codex CLI")
            self._update(job_id, progress=30, message="正在通过 npm 安装固定版本 Codex CLI…")
            r = _run([npm, "install", "-g", CODEX_PACKAGE], timeout=600)
            if r.returncode != 0: raise RuntimeError(_tail(r.stderr or r.stdout, 800))
            return "Codex CLI 安装命令已完成；请刷新检查并核对版本"
        if action == "download_publisher":
            self._update(job_id, progress=25, message="正在下载发布器仓库（GitHub）…")
            result = env.publisher_installer.download(
                target_dir=params.get("target_dir"),
                request_id=str(job.get("request_id") or job_id),
            )
            self._update(job_id, progress=90, message="发布器仓库下载完成")
            return f"发布器仓库已下载到 {result.get('target_dir')}（{result.get('files')} 个文件）"
        if action == "install_publisher_env":
            if not env.publisher_installer.status().get("installed"):
                raise RuntimeError("发布器仓库尚未下载；请先执行“下载发布器仓库”")
            py = env.publisher_dir / ".venv" / "Scripts" / "python.exe"
            self._update(job_id, progress=25, message="创建/复用相邻发布器虚拟环境…")
            if not py.is_file():
                r = _run([sys.executable, "-m", "venv", str(env.publisher_dir / ".venv")], cwd=env.publisher_dir, timeout=180)
                if r.returncode != 0: raise RuntimeError(_tail(r.stderr or r.stdout, 800))
            self._update(job_id, progress=65, message="正在安装发布器 Python 依赖（pip -e .）…")
            r = _run([str(py), "-m", "pip", "install", "-e", "."], cwd=env.publisher_dir, timeout=900, env={**os.environ, "PYTHONUTF8": "1"})
            if r.returncode != 0: raise RuntimeError(_tail(r.stderr or r.stdout, 900))
            return "发布器 Python 环境初始化完成"
        if action == "start_publisher_service":
            book_id = params.get("book_id")
            book_dir = params.get("book_dir")
            if book_id and not book_dir:
                raise RuntimeError("启动发布器需要当前书目录 book_dir；请从书桌重新发起")
            port = params.get("port") or 8770
            self._update(job_id, progress=35, message="正在启动发布器工作台…")
            result = env.publisher_runtime.start(
                book_id=book_id, book_dir=book_dir, port=port, data_dir=params.get("data_dir"),
            )
            if result.get("already_running"):
                return "发布器已在运行"
            actual_port = result.get("port") or port
            bootstrap_url = env._publisher_bootstrap_url(actual_port)
            self._update(job_id, progress=55, message="发布器进程已启动，等待健康检查…")
            for _ in range(30):
                time.sleep(0.5)
                if self.cancel_events[job_id].is_set(): raise SetupCancelled()
                if env._http_json(bootstrap_url):
                    return f"发布器已启动（PID {result.get('pid')}）"
            raise RuntimeError("发布器尚未响应，请查看 .pipeline-runtime/setup-publisher.log")
        if action == "stop_publisher_service":
            self._update(job_id, progress=40, message="正在停止发布器工作台…")
            result = env.publisher_runtime.stop()
            return str(result.get("detail") or ("已停止发布器" if result.get("stopped") else "没有运行中的发布器"))
        if action == "start_browser":
            py = env.publisher_dir / ".venv" / "Scripts" / "python.exe"
            if not py.is_file(): raise RuntimeError("请先初始化发布器 Python 环境")
            if env._http_json(env.cdp_url + "/json/version", 0.6): return "专用 Chrome 已连接"
            self._update(job_id, progress=45, message="正在启动发布器专用 Chrome…")
            r = _run([str(py), "-m", "fanqie", "browser", "--start"], cwd=env.publisher_dir, timeout=60)
            if r.returncode != 0: raise RuntimeError(_tail(r.stderr or r.stdout, 800))
            if not env._http_json(env.cdp_url + "/json/version", 1.0): raise RuntimeError("命令返回但 CDP 未连接；请查看 Chrome 窗口")
            return "专用 Chrome 已启动；若尚未登录，请由作者本人在弹出窗口登录后点击“检查登录”"
        if action == "check_login":
            gateway = HttpPublisherGateway(env.publisher_url, timeout=4)
            safe_time = re.sub(r"[^A-Za-z0-9._:-]", "-", now())
            sub = gateway._request("POST", "/api/connection/check", {"foreground": False}, key="setup-login-check-" + safe_time)
            jid = sub.get("job_id") if isinstance(sub, dict) else None
            if not jid: raise RuntimeError("发布器未返回登录检查任务")
            for _ in range(30):
                time.sleep(1)
                job = gateway.get_job(jid)
                if job.get("state") not in {"QUEUED", "RUNNING", "WAITING_LOGIN", "STOPPING"}: break
            conn = gateway.connection()
            if not conn.get("connected") or conn.get("login") != "LOGGED_IN": raise RuntimeError("尚未登录；请由作者在专用 Chrome 完成登录")
            return f"登录有效：{conn.get('account_name') or '已连接'}"
        raise RuntimeError("未知环境动作")
