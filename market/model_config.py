from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / ".lllm_config"
LEGACY_MODEL_ROLES = ("sonnet", "opus", "fable", "haiku", "subagent")


def _empty_config() -> dict:
    return {"BASEURL": "", "APIKEY": "", "MODELNAME": "", "MODELS": [], "USE_LOCAL_CODEX": True}


def _normalize_models(value: dict) -> list[dict]:
    models = []
    seen = set()
    raw_models = value.get("MODELS") if isinstance(value.get("MODELS"), list) else []
    for item in raw_models:
        if isinstance(item, str):
            name, context_1m = item.strip(), False
        elif isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            context_1m = bool(item.get("context_1m", False))
        else:
            continue
        if name and name not in seen:
            seen.add(name)
            models.append({"name": name, "context_1m": context_1m})

    # 兼容上一版角色映射配置：按原顺序迁移为故障切换模型池并去重。
    raw_map = value.get("MODEL_MAP") if isinstance(value.get("MODEL_MAP"), dict) else {}
    raw_1m = value.get("CONTEXT_1M") if isinstance(value.get("CONTEXT_1M"), dict) else {}
    for role in LEGACY_MODEL_ROLES:
        name = str(raw_map.get(role, "")).strip()
        if name and name not in seen:
            seen.add(name)
            models.append({"name": name, "context_1m": bool(raw_1m.get(role, False))})

    legacy_name = str(value.get("MODELNAME", "")).strip()
    if legacy_name and legacy_name not in seen:
        models.insert(0, {"name": legacy_name, "context_1m": False})
    return models


def _normalize_config(value: dict) -> dict:
    config = _empty_config()
    config["BASEURL"] = str(value.get("BASEURL", "")).strip()
    config["APIKEY"] = str(value.get("APIKEY", "")).strip()
    config["MODELS"] = _normalize_models(value)
    config["MODELNAME"] = config["MODELS"][0]["name"] if config["MODELS"] else str(value.get("MODELNAME", "")).strip()
    complete_remote = bool(config["BASEURL"] and config["APIKEY"] and config["MODELNAME"])
    config["USE_LOCAL_CODEX"] = bool(value.get("USE_LOCAL_CODEX", not complete_remote)) or not complete_remote
    return config


def load_model_config(path: Path | None = None) -> dict:
    target = Path(path or CONFIG_PATH)
    if not target.exists():
        return _empty_config()
    try:
        value = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"模型配置文件无法读取：{exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("模型配置文件格式无效")
    return _normalize_config(value)


def _validate_base_url(value: str) -> str:
    value = value.strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("BASEURL 必须是完整的 http:// 或 https:// 地址")
    if parsed.path.rstrip("/").endswith("/responses"):
        raise ValueError("BASEURL 请填写 API 根地址，例如 https://api.example.com/v1，不要包含 /responses")
    return value


def save_model_config(payload: dict, path: Path | None = None) -> dict:
    target = Path(path or CONFIG_PATH)
    current = load_model_config(target)
    if payload.get("USE_LOCAL_CODEX") is True:
        # 切回本机 CLI 时保留网关凭据，方便以后再次启用。
        value = {**current, "USE_LOCAL_CODEX": True}
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(target)
        return public_model_config(value, target)
    base_url = _validate_base_url(str(payload.get("BASEURL", "") or current["BASEURL"]))
    api_key = str(payload.get("APIKEY", "")).strip() or current["APIKEY"]
    if not api_key:
        raise ValueError("APIKEY 不能为空")

    if isinstance(payload.get("MODELS"), list):
        models = _normalize_models({"MODELS": payload["MODELS"]})
    else:
        # 兼容旧前端/旧 API 调用。
        models = _normalize_models(payload)
        if not models:
            models = current["MODELS"]
    if not models:
        raise ValueError("至少需要配置一个实际请求模型")
    value = {
        "BASEURL": base_url,
        "APIKEY": api_key,
        "MODELNAME": models[0]["name"],
        "MODELS": models,
        "USE_LOCAL_CODEX": False,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    temporary.replace(target)
    return public_model_config(value, target)


def public_model_config(value: dict | None = None, path: Path | None = None) -> dict:
    target = Path(path or CONFIG_PATH)
    value = value or load_model_config(target)
    api_key = value.get("APIKEY", "")
    hint = f"••••{api_key[-4:]}" if api_key else ""
    normalized = _normalize_config(value)
    return {
        "BASEURL": normalized.get("BASEURL", ""),
        "MODELNAME": normalized.get("MODELNAME", ""),
        "MODELS": normalized.get("MODELS", []),
        "use_local_codex": normalized.get("USE_LOCAL_CODEX", True),
        "api_key_configured": bool(api_key),
        "api_key_hint": hint,
        "config_file": target.name,
    }


def require_model_config(path: Path | None = None) -> dict:
    """返回当前模型配置；缺失或不完整时自动退回本机 Codex CLI 默认配置。"""
    return load_model_config(path)


def reset_model_config(path: Path | None = None) -> dict:
    target = Path(path or CONFIG_PATH)
    target.unlink(missing_ok=True)
    return public_model_config(_empty_config(), target)


def fetch_available_models(payload: dict, path: Path | None = None, opener=None) -> dict:
    """查询 OpenAI 兼容的 /models；允许使用尚未保存的表单值。"""

    current = load_model_config(path)
    base_url = _validate_base_url(str(payload.get("BASEURL", "") or current["BASEURL"]))
    api_key = str(payload.get("APIKEY", "")).strip() or current["APIKEY"]
    if not api_key:
        raise ValueError("请先填写 APIKEY，或保存一份已有密钥的配置")
    endpoint = f"{base_url}/models"
    request = Request(
        endpoint,
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        method="GET",
    )
    open_request = opener or urlopen
    try:
        with open_request(request, timeout=15) as response:
            raw = response.read(1_048_577)
    except HTTPError as exc:
        detail = exc.read(500).decode("utf-8", errors="replace").strip()
        raise ValueError(f"模型列表请求失败（HTTP {exc.code}）：{detail or exc.reason}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise ValueError(f"模型列表请求失败：{getattr(exc, 'reason', exc)}") from exc
    if len(raw) > 1_048_576:
        raise ValueError("模型列表响应超过 1 MB，已拒绝处理")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("模型列表接口没有返回有效 JSON") from exc
    rows = value.get("data") if isinstance(value, dict) else None
    if not isinstance(rows, list):
        raise ValueError("模型列表响应缺少 data 数组")
    models = []
    seen = set()
    for item in rows:
        model_id = str(item.get("id", "")).strip() if isinstance(item, dict) else ""
        if model_id and model_id not in seen:
            seen.add(model_id)
            models.append(model_id)
    if not models:
        raise ValueError("模型列表为空，未找到 data[].id")
    return {"models": models, "count": len(models), "endpoint": endpoint}
