"""发布工作台融合：安装检测/安全下载、单实例运行时与仅当前书共享契约。

本模块只做本地文件与进程管理：不执行下载包中的脚本，不访问平台，不输出
其它书、模型配置、API Key、Cookie 或原始日志。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from .errors import ConflictError, ValidationError
from .store import now

GITHUB_URL = "https://github.com/a-big-fish/Fanqie-Auto-Publish"
ARCHIVE_URL = "https://github.com/a-big-fish/Fanqie-Auto-Publish/archive/refs/heads/main.zip"
DEFAULT_PORT = 8770
PROBE_CACHE_TTL = 1.0
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
MAX_EXTRACT_BYTES = 500 * 1024 * 1024
CURRENT_BOOK_CONTRACT = "penzhen-current-book@1"
CURRENT_BOOK_EXCLUDED = ["other_books", "model_config", "api_keys", "cookies", "raw_logs"]
RELEASE_PROFILE_FIELDS = (
    "book_title", "pen_name", "mode", "audience", "protagonist1", "protagonist2",
    "synopsis", "reading_tags", "content_tags", "cover_prompt", "cover_strategy",
)


def _probe_bootstrap(port: int = DEFAULT_PORT, timeout: float = 1.2) -> bool:
    """只读探测本机发布器健康接口；任何失败都视为未运行。"""
    url = f"http://127.0.0.1:{int(port)}/api/bootstrap"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            raw = response.read(262_144)
        value = json.loads(raw.decode("utf-8"))
    except Exception:
        return False
    return isinstance(value, dict)


def _is_repo(path: Path) -> bool:
    return path.is_dir() and (path / "pyproject.toml").is_file() and (path / "fanqie").is_dir()


def _read_version(repo: Path) -> str | None:
    pyproject = repo / "pyproject.toml"
    if pyproject.is_file():
        try:
            text = pyproject.read_text(encoding="utf-8")
        except OSError:
            text = ""
        if text:
            try:
                import tomllib

                data = tomllib.loads(text)
                version = data.get("project", {}).get("version")
                if isinstance(version, str) and version.strip():
                    return version.strip()
            except Exception:
                pass
            match = re.search(
                r'(?ms)^\[project\][^\[]*?^version\s*=\s*["\']([^"\']+)["\']', text
            )
            if match:
                return match.group(1).strip()
    init = repo / "fanqie" / "__init__.py"
    if init.is_file():
        try:
            text = init.read_text(encoding="utf-8")
        except OSError:
            text = ""
        match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
        if match:
            return match.group(1).strip()
    return None


def _is_link(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        pass
    try:
        os.readlink(path)
        return True
    except OSError:
        return False


def _remove_link(path: Path) -> None:
    """只移除链接本身；绝不递归删除链接目标。"""
    try:
        if path.is_dir():
            os.rmdir(path)
        else:
            os.unlink(path)
    except OSError:
        try:
            os.unlink(path)
        except OSError:
            pass


def _count_files(path: Path) -> int:
    try:
        return sum(1 for item in path.rglob("*") if item.is_file())
    except OSError:
        return 0


def _safe_extract(archive: Path, dest: Path) -> int:
    """安全解压：拒绝绝对路径、`..`、盘符、符号链接与超限内容。"""
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    count = 0
    total = 0
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            raw_name = info.filename
            name = raw_name.replace("\\", "/")
            if not name or name in {".", "./"}:
                continue
            parts = PurePosixPath(name).parts
            if name.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
                raise ValidationError(f"压缩包包含不安全路径：{raw_name}")
            target = (dest / name).resolve()
            if target != dest and dest not in target.parents:
                raise ValidationError(f"压缩包条目逃逸目标目录：{raw_name}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ValidationError(f"压缩包包含符号链接，已拒绝：{raw_name}")
            total += info.file_size
            if total > MAX_EXTRACT_BYTES:
                raise ValidationError("压缩包解压后超过大小上限，已拒绝")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
            count += 1
    return count


def _repo_root(extract: Path) -> Path:
    """GitHub 归档通常带一层顶层目录；只剥离唯一且有效的仓库目录。"""
    if _is_repo(extract):
        return extract
    children = [item for item in extract.iterdir() if item.is_dir()]
    if len(children) == 1 and _is_repo(children[0]):
        return children[0]
    return extract


def _default_fetcher(url: str, dest_path: Path) -> None:
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "penzhen-publisher-setup/1"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            length = response.headers.get("Content-Length")
            if length:
                try:
                    if int(length) > MAX_DOWNLOAD_BYTES:
                        raise ValidationError("发布器压缩包超过 100 MB 上限，已拒绝")
                except ValueError:
                    pass
            total = 0
            with dest.open("wb") as output:
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_DOWNLOAD_BYTES:
                        raise ValidationError("发布器压缩包超过 100 MB 上限，已拒绝")
                    output.write(chunk)
    except ValidationError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ValidationError(f"下载发布器压缩包失败：{getattr(exc, 'reason', exc)}") from exc


def _default_stop(pid: Any) -> None:
    if pid is None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    else:
        os.kill(int(pid), signal.SIGTERM)


def _pid_command_line(pid: Any) -> str | None:
    """只读读取 PID 的命令行；无法读取时返回 None，绝不猜测。"""
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return None
    if os.name == "nt":
        commands = [
            [
                "powershell", "-NoProfile", "-NonInteractive", "-Command",
                f"(Get-CimInstance Win32_Process -Filter \"ProcessId={pid_int}\").CommandLine",
            ],
            ["wmic", "process", "where", f"processid={pid_int}", "get", "commandline", "/value"],
        ]
        for command in commands:
            try:
                result = subprocess.run(
                    command, capture_output=True, text=True, timeout=10, check=False,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            text = (result.stdout or "").strip()
            if result.returncode == 0 and text:
                if "CommandLine=" in text:
                    text = text.split("CommandLine=", 1)[1].strip()
                return text or None
        return None
    try:
        raw = Path(f"/proc/{pid_int}/cmdline").read_bytes()
    except OSError:
        return None
    text = raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
    return text or None


class PublisherInstaller:
    """检测相邻发布器仓库，并支持预览/安全下载到可控目录。"""

    def __init__(
        self,
        root: Path,
        publisher_dir: Path,
        *,
        fetcher: Callable[[str, Path], Any] | None = None,
        probe: Callable[[], Any] | None = None,
    ):
        self.root = Path(root)
        self.publisher_dir = Path(publisher_dir)
        self._fetcher = fetcher or _default_fetcher
        self._probe = probe
        self._last_request_id = ""
        self._probe_cache: tuple[float, bool] | None = None

    def _running(self) -> bool:
        current = time.monotonic()
        if self._probe_cache is not None:
            cached_at, cached = self._probe_cache
            if current - cached_at < PROBE_CACHE_TTL:
                return cached
        if self._probe is not None:
            try:
                value = bool(self._probe())
            except Exception:
                value = False
        else:
            value = _probe_bootstrap()
        self._probe_cache = (current, value)
        return value

    def status(self) -> dict[str, Any]:
        repo = self.publisher_dir
        installed = _is_repo(repo)
        version = _read_version(repo) if installed else None
        running = self._running()
        if installed:
            if version is None:
                state = "incompatible"
                detail = "发布器目录存在但无法读取版本；请核对仓库完整性"
            elif running:
                state = "running"
                detail = f"发布器 v{version} 正在运行"
            else:
                state = "installed_not_running"
                detail = f"发布器 v{version} 已安装，未运行"
        else:
            if repo.exists() and (not repo.is_dir() or any(repo.iterdir())):
                state = "incompatible"
                detail = "目标目录存在但不是有效的发布器仓库（需要 pyproject.toml 与 fanqie/）"
            else:
                state = "not_installed"
                detail = "未找到发布器仓库；可下载到目标目录"
        preview = self.preview_download()
        return {
            "state": state,
            "installed": installed,
            "running": running,
            "repo_dir": str(repo),
            "version": version,
            "github_url": GITHUB_URL,
            "install_command": f'git clone {GITHUB_URL} "{repo}"',
            "target_dir": str(repo),
            "can_download": bool(preview["allowed"]),
            "detail": detail,
        }

    def preview_download(self, target_dir: Path | str | None = None) -> dict[str, Any]:
        target = Path(target_dir) if target_dir is not None else self.publisher_dir
        root = self.root.resolve()
        resolved = target.resolve()
        is_link = _is_link(target)
        exists = target.exists() or is_link
        non_empty = bool(exists and target.is_dir() and any(target.iterdir()))
        allowed = True
        reason = "目标目录不存在或为空，可以下载"
        if resolved == root or root in resolved.parents:
            allowed = False
            reason = "目标目录不能位于笔阵项目目录内"
        elif is_link:
            allowed = False
            reason = "目标路径是符号链接/junction，拒绝覆盖"
        elif exists and not target.is_dir():
            allowed = False
            reason = "目标路径已存在且不是目录，拒绝覆盖"
        elif non_empty:
            allowed = False
            reason = "目标目录已存在且非空，拒绝覆盖"
        return {
            "target_dir": str(target),
            "exists": exists,
            "non_empty": non_empty,
            "allowed": allowed,
            "reason": reason,
            "url": ARCHIVE_URL,
        }

    def download(self, target_dir: Path | str | None = None, *, request_id: str = "") -> dict[str, Any]:
        target = Path(target_dir) if target_dir is not None else self.publisher_dir
        preview = self.preview_download(target)
        if not preview["allowed"]:
            if _is_repo(target) and request_id and request_id == self._last_request_id:
                return {"target_dir": str(target), "downloaded": False, "files": _count_files(target)}
            raise ConflictError(preview["reason"])
        target.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="penzhen-publisher-", dir=str(target.parent)))
        try:
            archive = work / "archive.zip"
            try:
                self._fetcher(ARCHIVE_URL, archive)
            except ValidationError:
                raise
            except Exception as exc:
                raise ValidationError(f"下载发布器压缩包失败：{exc}") from exc
            if not archive.is_file() or archive.stat().st_size == 0:
                raise ValidationError("下载结果不是有效的压缩包")
            extract = work / "extract"
            try:
                files = _safe_extract(archive, extract)
            except ValidationError:
                raise
            except (zipfile.BadZipFile, OSError) as exc:
                raise ValidationError(f"发布器压缩包无效：{exc}") from exc
            root = _repo_root(extract)
            if not _is_repo(root):
                raise ValidationError("下载内容不是有效的发布器仓库（缺少 pyproject.toml 或 fanqie/）")
            if target.exists():
                if target.is_dir() and not any(target.iterdir()):
                    target.rmdir()
                else:
                    raise ConflictError("目标目录已存在且非空，拒绝覆盖")
            try:
                os.replace(root, target)
            except OSError:
                shutil.move(str(root), str(target))
            self._last_request_id = request_id
            return {"target_dir": str(target), "downloaded": True, "files": files}
        finally:
            shutil.rmtree(work, ignore_errors=True)


class PublisherRuntime:
    """发布器单实例运行时：持久化 PID/日志/共享范围，支持启动与停止。"""

    def __init__(
        self,
        root: Path,
        publisher_dir: Path,
        *,
        probe: Callable[[], Any] | None = None,
        popen: Callable[..., Any] | None = None,
        stop_process: Callable[[Any], Any] | None = None,
    ):
        self.root = Path(root)
        self.publisher_dir = Path(publisher_dir)
        self.runtime_path = self.root / ".pipeline-runtime" / "publisher-runtime.json"
        self.log_path = self.root / ".pipeline-runtime" / "setup-publisher.log"
        self.scope_root = self.root / ".pipeline-runtime" / "publisher-workspace"
        self._probe = probe
        self._popen = popen
        self._stop_process = stop_process
        self._port = DEFAULT_PORT
        self._probe_cache: tuple[float, bool] | None = None

    def read(self) -> dict[str, Any] | None:
        try:
            value = json.loads(self.runtime_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def write(self, data: dict[str, Any]) -> dict[str, Any]:
        self.runtime_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.runtime_path.with_name(self.runtime_path.name + ".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, self.runtime_path)
        self._probe_cache = None
        return data

    def clear(self) -> None:
        try:
            self.runtime_path.unlink()
        except FileNotFoundError:
            pass
        self._probe_cache = None

    def is_running(self, *, force: bool = False) -> bool:
        current = time.monotonic()
        if not force and self._probe_cache is not None:
            cached_at, cached = self._probe_cache
            if current - cached_at < PROBE_CACHE_TTL:
                return cached
        if self._probe is not None:
            try:
                value = bool(self._probe())
            except Exception:
                value = False
        else:
            port = self._port
            data = self.read()
            if data and data.get("port"):
                try:
                    port = int(data["port"])
                except (TypeError, ValueError):
                    pass
            value = _probe_bootstrap(port)
        self._probe_cache = (current, value)
        return value

    def _python(self) -> Path:
        if os.name == "nt":
            venv = self.publisher_dir / ".venv" / "Scripts" / "python.exe"
        else:
            venv = self.publisher_dir / ".venv" / "bin" / "python"
        if self._popen is not None:
            return venv if venv.is_file() else Path(sys.executable)
        if not _is_repo(self.publisher_dir):
            raise ValidationError("发布器未安装或目录无效；请先下载/安装发布器")
        if not venv.is_file():
            raise ValidationError("发布器 Python 环境未初始化；请先创建 .venv 并安装依赖")
        return venv

    def start(
        self,
        book_id: str | None = None,
        *,
        book_dir: Path | str | None = None,
        port: int = DEFAULT_PORT,
        data_dir: Path | str | None = None,
    ) -> dict[str, Any]:
        scope_root = self.scope_root
        book_path = Path(book_dir) if book_dir is not None else None
        if book_path is not None and book_id is None:
            book_id = book_path.name
        workspace = scope_root / book_id if book_id is not None else scope_root
        if self.is_running(force=True):
            existing = self.read() or {}
            if book_id is not None and existing.get("book_id") != book_id:
                raise ConflictError("发布器已在运行且共享范围不同；请先停止再切换当前书")
            existing_workspace = existing.get("workspace")
            if existing_workspace and Path(existing_workspace).resolve() != workspace.resolve():
                raise ConflictError("发布器已在运行且共享范围不同；请先停止再切换当前书")
            return {**existing, "already_running": True}
        scope_path: Path | None = None
        created_scope = False
        if book_path is not None:
            scope_path, created_scope = _create_book_scope(book_id, book_path, scope_root)
        else:
            workspace.mkdir(parents=True, exist_ok=True)
        try:
            data_path = (
                Path(data_dir)
                if data_dir is not None
                else self.publisher_dir / ".fanqie" / "web-recovery-preview"
            )
            data_path.mkdir(parents=True, exist_ok=True)
            python = self._python()
            command = [
                str(python), "-m", "fanqie", "web", "--port", str(int(port)),
                "--workspace", str(workspace), "--data-dir", str(data_path), "--no-open-browser",
            ]
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            log_handle = self.log_path.open("ab")
            kwargs: dict[str, Any] = {
                "cwd": str(self.publisher_dir),
                "stdin": subprocess.DEVNULL,
                "stdout": log_handle,
                "stderr": subprocess.STDOUT,
                "env": {**os.environ, "PYTHONUTF8": "1"},
            }
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            try:
                if self._popen is not None:
                    proc = self._popen(command, **kwargs)
                else:
                    proc = subprocess.Popen(command, **kwargs)
            finally:
                log_handle.close()
        except Exception:
            if created_scope and scope_path is not None:
                try:
                    remove_book_scope(scope_path)
                except Exception:
                    pass
            raise
        pid = getattr(proc, "pid", proc)
        data = {
            "pid": pid,
            "log": str(self.log_path),
            "workspace": str(workspace),
            "book_id": book_id,
            "started_at": now(),
            "port": int(port),
            "data_dir": str(data_path),
        }
        self.write(data)
        self._port = int(port)
        return {**data, "already_running": False}

    def stop(self) -> dict[str, Any]:
        data = self.read()
        if data is None:
            return {"stopped": False, "pid": None, "detail": "没有运行中的发布器"}
        pid = data.get("pid")
        if pid is None:
            self.clear()
            return {"stopped": False, "pid": None, "detail": "运行记录缺少 PID，已清理"}
        if not self.is_running(force=True):
            self.clear()
            return {"stopped": False, "pid": pid, "detail": "发布器未在运行，已清理过期运行记录"}
        verified, reason = self._verify_pid(pid)
        if not verified:
            return {"stopped": False, "pid": pid, "detail": f"未终止进程：{reason}"}
        try:
            if self._stop_process is not None:
                self._stop_process(pid)
            else:
                _default_stop(pid)
        except Exception as exc:
            return {"stopped": False, "pid": pid, "detail": f"停止发布器失败：{exc}"}
        self.clear()
        return {"stopped": True, "pid": pid, "detail": "已停止发布器"}

    def _verify_pid(self, pid: Any) -> tuple[bool, str]:
        """确认持久化 PID 仍属于发布器；无法确认时拒绝终止。"""
        if self._stop_process is not None:
            return True, "使用注入的停止函数，跳过进程身份校验"
        command = _pid_command_line(pid)
        if not command:
            return False, "无法读取 PID 命令行，未终止进程"
        lowered = command.lower()
        if "fanqie" not in lowered and "publisher" not in lowered:
            return False, "PID 命令行不属于发布器，未终止进程"
        return True, "已确认 PID 属于发布器"


def create_book_scope(book_id: str, book_dir: Path, scope_root: Path) -> Path:
    """为当前书建立隔离共享范围：scope_root/book_id/<book_dir.name>。"""
    return _create_book_scope(book_id, book_dir, scope_root)[0]


def _create_book_scope(book_id: str, book_dir: Path, scope_root: Path) -> tuple[Path, bool]:
    """建立共享范围并返回 (scope, 本次是否新建)。"""
    book = Path(book_dir).resolve()
    if not book.is_dir():
        raise ValidationError(f"书目录不存在：{book}")
    scope = Path(scope_root) / str(book_id) / book.name
    if scope.exists() or _is_link(scope):
        if _is_link(scope) and scope.resolve() == book:
            return scope, False
        raise ConflictError(f"共享范围路径已存在且指向其他位置：{scope}")
    scope.parent.mkdir(parents=True, exist_ok=True)
    created = False
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(scope), str(book)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        created = result.returncode == 0 and scope.exists()
    if not created:
        try:
            os.symlink(str(book), str(scope), target_is_directory=True)
            created = True
        except OSError as exc:
            raise ValidationError(f"无法创建当前书共享范围（junction/符号链接）：{exc}") from exc
    try:
        resolved = scope.resolve()
    except OSError as exc:
        _remove_link(scope)
        raise ValidationError(f"无法校验共享范围：{exc}") from exc
    if resolved != book:
        _remove_link(scope)
        raise ValidationError("共享范围未指向当前书目录，已清理")
    return scope, True


def remove_book_scope(scope_path: Path) -> bool:
    """只移除 junction/符号链接本身；普通目录拒绝删除。"""
    scope = Path(scope_path)
    if not (scope.exists() or _is_link(scope)):
        return False
    if not _is_link(scope):
        raise ValidationError("拒绝删除非 junction/符号链接的路径")
    _remove_link(scope)
    return True


def _profile_fields(release_profile: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(release_profile, dict) or release_profile.get("status") != "confirmed":
        return None
    raw = release_profile.get("fields")
    if isinstance(raw, dict) and isinstance(raw.get("fields"), dict):
        fields = raw["fields"]
    elif isinstance(raw, dict):
        fields = raw
    else:
        fields = {}
    result: dict[str, Any] = {}
    for key in RELEASE_PROFILE_FIELDS:
        if key in {"cover_prompt", "cover_strategy"}:
            value = release_profile.get(key, fields.get(key))
        else:
            value = fields.get(key)
        if key in {"reading_tags", "content_tags"}:
            result[key] = (
                {str(k): str(v) for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}
                if isinstance(value, dict)
                else {}
            )
        else:
            result[key] = value if value is not None else ""
    return result


def current_book_share(
    book_id: str,
    book: dict[str, Any],
    release_profile: dict[str, Any] | None = None,
    platform: dict[str, Any] | None = None,
    gate: dict[str, Any] | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """只返回当前书允许字段；其它书、模型配置、Key、Cookie、原始日志一律排除。"""
    book = book if isinstance(book, dict) else {}
    book_out = {
        "id": book_id or book.get("id"),
        "title": book.get("title"),
        "directory": book.get("directory"),
    }
    platform_source = platform if isinstance(platform, dict) else {}
    platform_out = {
        "book_id": platform_source.get("book_id", platform_source.get("id", book.get("platform_book_id"))),
        "title": platform_source.get("title", book.get("platform_title")),
        "mode": platform_source.get("mode", book.get("platform_book_mode")),
    }
    gate_source = gate if isinstance(gate, dict) else {}
    approved = gate_source.get("approved_chapters", gate_source.get("approved", []))
    pending = gate_source.get("pending", [])
    gate_out = {
        "approved_chapters": list(approved) if isinstance(approved, (list, tuple)) else [],
        "pending": list(pending) if isinstance(pending, (list, tuple)) else [],
    }
    diag_source = diagnostics if isinstance(diagnostics, dict) else {}
    warnings = diag_source.get("warnings", [])
    diag_out = {
        "summary": str(diag_source.get("summary", "")),
        "warnings": [str(item) for item in warnings] if isinstance(warnings, (list, tuple)) else [],
    }
    return {
        "contract": CURRENT_BOOK_CONTRACT,
        "book": book_out,
        "release_profile": _profile_fields(release_profile),
        "platform": platform_out,
        "gate": gate_out,
        "diagnostics": diag_out,
        "excluded": list(CURRENT_BOOK_EXCLUDED),
    }
