"""远程朋友实例的路径硬门与最小角色隔离（不替代 OS 级沙箱）。"""

from __future__ import annotations

from pathlib import Path

from .errors import AuthorizationError


class RemoteAccessPolicy:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir():
            raise ValueError(f"远程工作根不存在：{self.root}")

    def inside(self, path: str | Path, label: str = "路径") -> Path:
        raw = Path(path).expanduser()
        if not raw.is_absolute():
            raise AuthorizationError(f"{label}必须是绝对路径，且位于远程根 {self.root} 内")
        resolved = raw.resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise AuthorizationError(f"远程模式只允许访问 {self.root} 内的{label}；已拒绝越界路径") from exc
        return resolved

    def ensure_existing_book(self, directory: str | Path) -> Path:
        path = self.inside(directory, "书目录")
        if path == self.root:
            raise AuthorizationError("书目录不能直接是远程根的根目录")
        return path

    def authorize_route(self, method: str, path: str) -> None:
        path = path.split("?", 1)[0]
        if not path.startswith("/api/pipeline/"):
            return
        if path.startswith("/api/pipeline/setup/"):
            raise AuthorizationError("远程实例不开放启动准备、安装、模型配置或系统任务")
        if path == "/api/pipeline/workspaces/pick-directory":
            raise AuthorizationError("远程实例不提供本机系统目录选择器；请手填远程根内的路径")
        protected = (
            "/publisher",
            "/release-profile",
            "/release-profiles",
            "/delivery",
            "/documents",
            "/global-reviews",
            "/supervisors",
            "/logs",
            "/locks",
            "/settings",
            "/market",
            "/rename",
        )
        if any(part in path for part in protected):
            raise AuthorizationError("远程实例禁止访问发布器、发布资料和平台交付能力")
