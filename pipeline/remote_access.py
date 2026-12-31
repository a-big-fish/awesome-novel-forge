"""朋友共享书桌。HTTP 路由、文件及身份均采取显式许可。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from .errors import AuthorizationError, ConflictError, ValidationError
from .store import payload_digest

HOST = "remote-test1.hunaochufang.xyz"
ROOT = Path(r"E:\novels\remote")
STATIC = {
    "/": "index.html",
    "/guest.js": "guest.js",
    "/guest.css": "guest.css",
    "/style.css": "../pipeline_v4/style.css",
    "/favicon.svg": "../pipeline_v4/favicon.svg",
}
MAX_BYTES = 32 * 1024 * 1024
MAX_FILES = 2048
READ = {
    **{
        name: ""
        for name in (
            "bootstrap",
            "capabilities",
            "health",
            "overview",
            "error-catalog",
            "metrics",
            "books/:",
            "books/:/progress",
            "proposals/:",
            "proposal-jobs/:",
            "writing-runs/:",
            "writing-runs/:/review-bundle",
            "books/:/documents",
        )
    },
    "books/:/documents/content": "path",
    "books/:/documents/history": "path",
    "books/:/documents/diff": "path from to",
    "books/:/export": "version",
}
WRITE = {
    "books": "title",
    "books/:/opening": "proposal_id idea answers instruction",
    "proposals/:/edit": "field value",
    "books/:/proposals": "idea",
    "books/:/proposals/revise": "proposal_id instruction",
    "proposals/:/answers": "answers",
    "proposals/:/confirm": "accept_recommended",
    "proposal-jobs/:/cancel": "",
    "books/:/writing-runs": "proposal_id",
    "writing-runs/:/execute": "",
    "writing-runs/:/cancel": "",
    "writing-runs/:/followup": "reply",
    "writing-runs/:/review": "decision reason version",
    "writing-runs/:/start-drafting": "count",
    "writing-runs/:/continue-next": "count",
    "writing-runs/:/revise": "instructions",
    "books/:/documents/save": "path content expected_sha256",
    "books/:/documents/restore": "path version_id expected_sha256",
    "books/:/documents/impact": "path content",
}


class TooLarge(ValidationError):
    pass


def require(condition):
    if not condition:
        raise AuthorizationError("远程访问被拒绝")


def check_entry(path: Path):
    s = path.lstat()
    require(
        not stat.S_ISLNK(s.st_mode)
        and not getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )
    require(stat.S_ISDIR(s.st_mode) or (stat.S_ISREG(s.st_mode) and s.st_nlink == 1))
    require(path.resolve(strict=True) == path.absolute())
    return s


def inspect_tree(directory: Path):
    check_entry(directory)
    for path in directory.iterdir():
        s = check_entry(path)
        if stat.S_ISDIR(s.st_mode):
            inspect_tree(path)


def document_path(value: str):
    require(isinstance(value, str))
    parts = value.split("/")
    require(len(parts) >= 2 and parts[0] in ("设定", "大纲") and value.lower().endswith(".md"))
    require(
        all(
            p
            and not p.startswith(".")
            and not p.endswith((" ", "."))
            and not Path(p).is_reserved()
            and not re.search(r'[\\:*?"<>|\x00-\x1f]', p)
            for p in parts
        )
    )
    return value


def checked_bytes(path, limit):
    before = check_entry(path)
    if before.st_size > limit:
        raise TooLarge("稿件超出限制")
    with path.open("rb") as stream:
        require(os.path.samestat(before, os.fstat(stream.fileno())))
        raw = stream.read(limit + 1)
        require(os.path.samestat(before, check_entry(path)))
    if len(raw) > limit:
        raise TooLarge("稿件超出限制")
    return raw


def manuscript(book: Path):
    inspect_tree(book)
    files, manifest, names = {}, {}, set()
    remaining = MAX_BYTES
    for folder in ("设定", "大纲", "正文"):
        for path in sorted((book / folder).rglob("*")):
            rel = path.relative_to(book)
            if any(p.startswith(".") for p in rel.parts) or path.suffix.lower() != ".md" or not path.is_file():
                continue
            name = rel.as_posix()
            require(name.casefold() not in names and not re.search(r"[:\\\x00-\x1f]", name))
            names.add(name.casefold())
            if len(names) > MAX_FILES:
                raise TooLarge("文件数量超出限制")
            data = checked_bytes(path, remaining)
            data.decode("utf-8-sig")
            remaining -= len(data)
            manifest[name] = hashlib.sha256(data).hexdigest()
            files[name] = data
    return payload_digest(manifest), files


def export_zip(book: Path, version: str, tmp: Path):
    digest, files = manuscript(book)
    if version != digest or not files:
        raise ConflictError("请刷新书稿版本")
    check_entry(tmp)
    with tempfile.TemporaryFile(dir=tmp) as stream:
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        if stream.tell() > MAX_BYTES:
            raise TooLarge("压缩包过大")
        with zipfile.ZipFile(stream) as archive:
            require(archive.namelist() == list(files) and all(archive.read(k) == v for k, v in files.items()))
        if manuscript(book)[0] != digest:
            raise ConflictError("书稿已变化")
        stream.seek(0)
        return stream.read()


class RemoteAccessPolicy:
    def __init__(self, root):
        self.root = Path(root).absolute()
        check_entry(self.root)
        require(self.root.is_dir())
        self.private = self.root / ".penzhen"
        self.books = self.root / "books"

    def inside(self, path, label):
        raw = Path(path)
        require(raw.is_absolute() and ".." not in raw.parts and raw.is_relative_to(self.root))
        require(raw.resolve() == raw and raw.resolve().is_relative_to(self.root))
        return raw

    def ensure_existing_book(self, directory):
        path = self.inside(directory, "书目录")
        require(path.parent == self.books and re.fullmatch(r"book-[a-zA-Z0-9-]+", path.name))
        check_entry(self.books)
        check_entry(path)
        require(path.is_dir())
        return path

    def authorize_route(self, method, path):
        url = urlsplit(path)
        require(
            not (url.scheme or url.netloc or url.fragment)
            and path.startswith("/")
            and not path.startswith("//")
        )
        if method in ("GET", "HEAD") and path in STATIC:
            return path, None, {}
        require(url.path.startswith("/api/pipeline/") and method in ("GET", "POST"))
        parts = url.path.removeprefix("/api/pipeline/").split("/")
        identifier = None
        if len(parts) > 1:
            identifier, parts[1] = parts[1], ":"
            require(re.fullmatch(r"[a-zA-Z0-9-]{1,100}", identifier))
        template = "/".join(parts)
        rules = READ if method == "GET" else WRITE
        require(template in rules)
        pairs = parse_qsl(
            url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=4, errors="strict"
        )
        query = dict(pairs)
        require(len(pairs) == len(query))
        require(set(query) == (set(rules[template].split()) if method == "GET" else set()))
        return template, identifier, query


def unique_dict(entries):
    values = dict(entries)
    if len(values) != len(entries):
        raise ValueError("JSON 字段重复")
    return values


def normalized_email(value):
    require(isinstance(value, str))
    email = value.strip().casefold()
    require(re.fullmatch(r"[^\s@,;*\x00-\x1f]+@[^\s@,;*\x00-\x1f]+", email))
    return email


def member_emails(cfg):
    """保留旧库的成员顺序和归属计算。"""
    require(isinstance(cfg, dict) and ("email" in cfg) != ("emails" in cfg))
    entries = [cfg["email"]] if "email" in cfg else cfg["emails"]
    require(isinstance(entries, list) and 1 <= len(entries) <= 2)
    members = {normalized_email(value) for value in entries}
    require(len(members) == len(entries))
    return tuple(sorted(members))


class AccessKeysUnavailable(Exception):
    """验签服务暂不可用，重新登录不能修复。"""


class AccessMemberMismatch(AuthorizationError):
    """已验签，但本机访问策略拒绝该邮箱。"""


class DeskMembership:
    """只对已通过签名、签发者、应用受众和时效校验的声明授权。"""

    def __init__(self, cfg):
        self.cloudflare = cfg.get("membership") == "cloudflare_access"
        if self.cloudflare:
            require("email" not in cfg and "emails" not in cfg)
            blocked = cfg.get("blocked_emails")
            require(isinstance(blocked, list))
            self.blocked = frozenset(normalized_email(value) for value in blocked)
            self.scope = ("cloudflare_access",)
            self.shared = True
        else:
            require("membership" not in cfg and "blocked_emails" not in cfg)
            self.scope = member_emails(cfg)
            self.shared = len(self.scope) > 1

    def authorize(self, claims):
        require(claims.get("type") == "app" and not claims.get("common_name"))
        require(isinstance(claims.get("sub"), str) and claims["sub"].strip())
        email = normalized_email(claims.get("email"))
        allowed = email not in self.blocked if self.cloudflare else email in self.scope
        if not allowed:
            raise AccessMemberMismatch("当前邮箱未获授权")
        return email


class AccessIdentity:
    """固定 Access 团队、应用与受邀人。请求头不能指定公钥地址或算法。"""

    def __init__(self, private):
        try:
            import jwt
            from jwt.algorithms import RSAAlgorithm  # noqa: F401
        except ImportError as exc:
            raise RuntimeError("远程模式需要 requirements-remote.lock 中的 JWT 依赖") from exc
        self.jwt = jwt
        self.path = private / "access.json"
        raw = checked_bytes(self.path, 16384)
        self.config_digest = hashlib.sha256(raw).digest()
        cfg = json.loads(raw, object_pairs_hook=unique_dict)
        self.issuer = cfg["issuer"]
        self.aud = cfg["aud"]
        self.membership = DeskMembership(cfg)
        require(re.fullmatch(r"https://[a-z0-9-]+\.cloudflareaccess\.com", self.issuer))
        require(re.fullmatch(r"[a-fA-F0-9]{64}", self.aud))
        require(cfg["enabled"] is True)
        self.owner = payload_digest([self.issuer, self.aud, *self.membership.scope])
        self.keys = jwt.PyJWKClient(self.issuer + "/cdn-cgi/access/certs", timeout=12)
        self.lock = threading.Lock()
        self.disabled = private / "DISABLED"

    def enabled(self):
        try:
            return (
                not os.path.lexists(self.disabled)
                and hashlib.sha256(checked_bytes(self.path, 16384)).digest() == self.config_digest
            )
        except (AuthorizationError, OSError, ValueError, RuntimeError):
            return False

    def warm_keys(self):
        """提前填充公钥缓存。失败时由后续请求重新获取，始终要求验签。"""
        try:
            with self.lock:
                self.keys.get_signing_keys()
        except (self.jwt.PyJWTError, OSError, ValueError):
            return False
        return True

    def verify(self, token):
        require(token and len(token) <= 16384 and self.enabled())
        try:
            with self.lock:
                key = self.keys.get_signing_key_from_jwt(token)
        except (
            self.jwt.exceptions.PyJWKClientConnectionError,
            self.jwt.exceptions.PyJWKSetError,
            OSError,
            json.JSONDecodeError,
        ) as exc:
            raise AccessKeysUnavailable from exc
        claims = self.jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=self.aud,
            issuer=self.issuer,
            options={"require": ["iss", "sub", "aud", "iat", "exp", "email", "type"]},
        )
        require(claims["exp"] > time.time())
        return claims
