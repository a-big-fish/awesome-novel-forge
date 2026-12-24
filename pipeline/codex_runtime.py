"""读取项目现有 `.lllm_config`，给生成 Codex 子进程构造强制网关参数。

仅适配配置与进程环境，不导入市场模块，不读取/记录市场报告。密钥只经子进程
环境传递，不进入命令行、数据库、日志或异常。生成调用一律 fail-closed：
必须明确配置项目网关，不尝试官方 ChatGPT 账号，也不回退到本机默认配置。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from .errors import ValidationError

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / ".lllm_config"
API_KEY_ENV = "NOVEL_CREATOR_MODEL_API_KEY"


@dataclass(frozen=True)
class CodexRuntime:
    use_local_codex: bool
    model_name: str | None
    provider_args: tuple[str, ...]
    secrets: tuple[tuple[str, str], ...] = ()

    def child_environment(self, base: Mapping[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ if base is None else base)
        for key, value in self.secrets:
            env[key] = value
        # Windows PowerShell may resolve a WindowsApps rg.exe alias to a denied
        # named pipe inside the Codex sandbox. Prefer the bundled real ripgrep.
        current_path = env.get("PATH", "")
        if not any(Path(part, "rg.exe").is_file() and Path(part, "rg.exe").stat().st_size > 100_000
                   for part in current_path.split(os.pathsep) if part and part.lower().endswith("codex-path")):
            candidates = list((Path.home() / ".codex" / "packages").glob("**/codex-path/rg.exe")) if (Path.home() / ".codex" / "packages").is_dir() else []
            if candidates:
                rg_dir = str(max(candidates, key=lambda p: p.stat().st_mtime).parent)
                env["PATH"] = rg_dir + os.pathsep + current_path
        return env

    def describe(self) -> dict[str, str | bool | None]:
        return {
            "use_local_codex": self.use_local_codex,
            "model": self.model_name,
            "gateway_host": None,
        }

    def validate_enforced(self) -> None:
        args = self.provider_args
        required = ("--ignore-user-config", "--model", 'model_provider="novel_creator"',
                    'model_providers.novel_creator.wire_api="responses"',
                    "model_providers.novel_creator.requires_openai_auth=false")
        if self.use_local_codex or not self.model_name or any(item not in args for item in required):
            raise ValidationError("生成 CLI 未携带强制项目网关参数，已拒绝启动")


def _models(value: dict) -> list[str]:
    names: list[str] = []
    for item in value.get("MODELS") or []:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str):
            name = name.strip()
            if name and name not in names:
                names.append(name)
    return names


def load_codex_runtime(config_path: Path | None = None) -> CodexRuntime:
    """只返回显式启用的项目网关运行参数；不提供官方账号/本机默认回退。"""

    path = Path(config_path or os.environ.get("PEN_PIPELINE_MODEL_CONFIG") or DEFAULT_CONFIG)
    if not path.is_file():
        raise ValidationError("未找到项目模型配置，已拒绝启动生成 CLI；不会回退官方 ChatGPT 账号")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError("模型配置无法读取或不是有效 JSON") from exc
    if not isinstance(value, dict) or value.get("USE_LOCAL_CODEX") is not False:
        raise ValidationError("项目模型配置未明确关闭本机 CLI/官方账号（USE_LOCAL_CODEX 必须为 false），已拒绝启动")
    models = _models(value)
    model = models[0] if models else str(value.get("MODELNAME", "")).strip()
    base_url = str(value.get("BASEURL", "")).strip().rstrip("/")
    api_key = str(value.get("APIKEY", "")).strip()
    parsed = urlsplit(base_url)
    if not model or parsed.scheme not in {"http", "https"} or not parsed.netloc or not api_key:
        raise ValidationError("自定义模型配置不完整；请检查项目模型配置，不在日志中输出密钥")
    args = (
        "--ignore-user-config",
        "--model",
        model,
        "-c",
        'model_provider="novel_creator"',
        "-c",
        'model_providers.novel_creator.name="Novel Creator Gateway"',
        "-c",
        f"model_providers.novel_creator.base_url={json.dumps(base_url)}",
        "-c",
        f'model_providers.novel_creator.env_key="{API_KEY_ENV}"',
        "-c",
        'model_providers.novel_creator.wire_api="responses"',
        "-c",
        "model_providers.novel_creator.requires_openai_auth=false",
    )
    runtime = CodexRuntime(False, model, args, ((API_KEY_ENV, api_key),))
    runtime.validate_enforced()
    return runtime
