"""柴柴内置 Web 管理后台后端（纯 Python 标准库 ThreadingHTTPServer，0 外部依赖）。

安全特性：
- PBKDF2-HMAC-SHA256 密码校验 / 环境变量密码支持 + IP 维度防爆破限流
- HttpOnly + SameSite=Lax HMAC-SHA256 签名会话 Cookie
- 所有写入型 API 强校验 X-Requested-With: ChaiChaiAdmin 防 CSRF
- 所有配置读取永不回传明文密钥（仅 *_configured 与 *_masked）
- 知识库文件名严格白名单正则 + 路径规范化校验防路径穿越
"""
from __future__ import annotations

import base64
from collections import defaultdict
import hashlib
import hmac
from http import cookies as http_cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .recap_engine import tg_message_link
from .image_gen import ImageGenError, STYLE_PRESETS
from .llm import LLMError, fetch_available_models
from .skill_brain import annotate_skill_update_status, validate_skill_safety
from .skill_learner import auto_derive_skill_meta, normalize_trigger, validate_learned_skill
from .web_search import analyze_search_query

log = logging.getLogger("chaichai.admin")

_COOKIE_NAME = "chaichai_admin_sid"
_CSRF_HEADER = "X-Requested-With"
_CSRF_VALUE = "ChaiChaiAdmin"
_SESSION_TTL = 7 * 86400
_MAX_BODY_BYTES = 4 * 1024 * 1024
_SAFE_KB_FILENAME_RE = re.compile(r"^[a-zA-Z0-9_\u4e00-\u9fff-]{1,80}\.md$")

_PKG_DIR = Path(__file__).resolve().parent
_UI_HTML_PATH = _PKG_DIR / "admin_ui.html"
_AVATAR_PATH = _PKG_DIR / "assets" / "chaichai_avatar.jpg"


def _hash_password(password: str, salt_hex: str | None = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"pbkdf2_sha256$120000${salt.hex()}${dk.hex()}"


def _verify_password_hash(password: str, encoded: str) -> bool:
    try:
        alg, iters_s, salt_hex, expected_hex = encoded.split("$", 3)
        if alg != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters_s))
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def _is_loopback_host(host: str) -> bool:
    return str(host or "").strip().lower() in {"127.0.0.1", "localhost", "::1"}


class AdminAuthManager:
    def __init__(self, bot: Any):
        self.bot = bot
        self._lock = threading.Lock()
        self._fail_window: dict[str, list[float]] = defaultdict(list)

    def _session_secret(self) -> bytes:
        sec = str(self.bot.base_config.admin_secret or "").strip()
        if sec:
            return sec.encode("utf-8")
        stored = self.bot.storage.get_kv("admin_session_secret", "")
        if not stored:
            stored = secrets.token_hex(32)
            self.bot.storage.set_kv("admin_session_secret", stored)
        return stored.encode("utf-8")

    def password_source(self) -> str:
        if self.bot.storage.get_kv("admin_password_hash", ""):
            return "database"
        if str(self.bot.base_config.admin_password or "").strip():
            return "env"
        return "unset"

    def needs_setup(self) -> bool:
        return self.password_source() == "unset"

    def setup_password(self, new_password: str) -> None:
        if not self.needs_setup():
            raise ValueError("管理后台已设置过密码，请直接登录")
        pwd = str(new_password or "").strip()
        if len(pwd) < 6:
            raise ValueError("密码至少需要 6 位字符")
        self.bot.storage.set_kv("admin_password_hash", _hash_password(pwd))

    def change_password(self, old_password: str, new_password: str) -> None:
        if not self.verify_password(old_password):
            raise ValueError("当前密码不正确")
        pwd = str(new_password or "").strip()
        if len(pwd) < 6:
            raise ValueError("新密码至少需要 6 位字符")
        self.bot.storage.set_kv("admin_password_hash", _hash_password(pwd))

    def verify_password(self, candidate: str) -> bool:
        pwd = str(candidate or "")
        if not pwd:
            return False
        db_hash = self.bot.storage.get_kv("admin_password_hash", "")
        if db_hash:
            return _verify_password_hash(pwd, db_hash)
        env_pwd = str(self.bot.base_config.admin_password or "").strip()
        if env_pwd:
            return hmac.compare_digest(pwd, env_pwd)
        return False

    def check_rate_limit(self, client_ip: str) -> bool:
        now = time.time()
        with self._lock:
            hist = [t for t in self._fail_window[client_ip] if now - t < 300.0]
            self._fail_window[client_ip] = hist
            return len(hist) < 12

    def note_failure(self, client_ip: str) -> None:
        now = time.time()
        with self._lock:
            hist = [t for t in self._fail_window[client_ip] if now - t < 300.0]
            hist.append(now)
            self._fail_window[client_ip] = hist

    def clear_failures(self, client_ip: str) -> None:
        with self._lock:
            self._fail_window.pop(client_ip, None)

    def issue_token(self) -> str:
        exp = int(time.time()) + _SESSION_TTL
        nonce = secrets.token_hex(12)
        payload = f"{exp}.{nonce}"
        sig = hmac.new(self._session_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def verify_token(self, token: str) -> bool:
        if not token or self.needs_setup():
            return False
        parts = str(token).split(".")
        if len(parts) != 3:
            return False
        exp_s, nonce, sig = parts
        if not exp_s.isdigit() or int(exp_s) < int(time.time()):
            return False
        payload = f"{exp_s}.{nonce}"
        expected = hmac.new(self._session_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)

    def get_or_create_pet_token(self) -> str:
        tok = str(self.bot.storage.get_kv("pet_api_token", "") or "").strip()
        if not tok:
            tok = "ccpet_" + secrets.token_hex(20)
            self.bot.storage.set_kv("pet_api_token", tok)
        return tok

    def rotate_pet_token(self) -> str:
        tok = "ccpet_" + secrets.token_hex(20)
        self.bot.storage.set_kv("pet_api_token", tok)
        return tok

    def verify_pet_token(self, candidate: str) -> bool:
        cand = str(candidate or "").strip()
        if not cand or len(cand) < 16:
            return False
        expected = str(self.bot.storage.get_kv("pet_api_token", "") or "").strip()
        if not expected:
            return False
        return hmac.compare_digest(cand, expected)


class ChaiChaiAdminServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], bot: Any):
        self.bot = bot
        self.auth = AdminAuthManager(bot)
        self.base_path = str(bot.base_config.admin_base_path or "").rstrip("/")
        super().__init__(server_address, AdminRequestHandler)


def create_admin_server(bot: Any, *, host: str = "127.0.0.1", port: int = 8096) -> ChaiChaiAdminServer:
    if not _is_loopback_host(host) and not str(bot.base_config.admin_password or "").strip() and not bot.storage.get_kv("admin_password_hash", ""):
        raise RuntimeError(
            "管理后台监听在非本机地址时，必须先设置 CHAICHAI_ADMIN_PASSWORD 环境变量以防裸奔！"
        )
    return ChaiChaiAdminServer((host, int(port)), bot)


def _safe_kb_path(kb_dir: Path, filename: str) -> Path:
    name = unquote(str(filename or "")).strip()
    if not _SAFE_KB_FILENAME_RE.fullmatch(name) or "/" in name or "\\" in name or ".." in name:
        raise ValueError("文件名仅允许中英文、数字、下划线与短横线，且必须以 .md 结尾")
    root = kb_dir.resolve()
    target = (root / name).resolve()
    if target.parent != root:
        raise ValueError("非法文件路径")
    return target


def _kb_file_meta(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    title = path.stem
    app = "general"
    tags = ""
    for line in text.splitlines()[:25]:
        s = line.strip()
        if s.startswith("# ") and title == path.stem:
            title = s[2:].strip()
        elif s.lower().startswith("app:"):
            app = s.split(":", 1)[1].strip().lower()
        elif s.lower().startswith("tags:"):
            tags = s.split(":", 1)[1].strip()
    st = path.stat()
    return {
        "name": path.name,
        "title": title,
        "app": app,
        "tags": tags,
        "size": st.st_size,
        "lines": len(text.splitlines()),
        "updated_at": st.st_mtime,
    }


class AdminRequestHandler(BaseHTTPRequestHandler):
    server: ChaiChaiAdminServer

    def address_string(self) -> str:
        return self.client_address[0] if self.client_address else "0.0.0.0"

    def log_message(self, fmt: str, *args) -> None:
        log.debug("admin %s - " + fmt, self.address_string(), *args)

    # ── Helpers ──────────────────────────────────────────────
    def _client_ip(self) -> str:
        fwd = self.headers.get("X-Real-IP") or self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        return fwd or (self.client_address[0] if self.client_address else "unknown")

    def _route_path(self) -> tuple[str, dict[str, list[str]]]:
        parsed = urlsplit(self.path)
        path = parsed.path or "/"
        bp = self.server.base_path
        if bp and path.startswith(bp):
            path = path[len(bp):] or "/"
        return path, parse_qs(parsed.query)

    def _is_authenticated(self) -> bool:
        raw_cookie = self.headers.get("Cookie") or ""
        if not raw_cookie:
            return False
        jar = http_cookies.SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return False
        morsel = jar.get(_COOKIE_NAME)
        return bool(morsel and self.server.auth.verify_token(morsel.value))

    def _is_pet_authenticated(self) -> bool:
        auth_h = str(self.headers.get("Authorization") or "").strip()
        if auth_h.lower().startswith("bearer "):
            if self.server.auth.verify_pet_token(auth_h[7:].strip()):
                return True
        x_tok = str(self.headers.get("X-Pet-Token") or "").strip()
        if x_tok and self.server.auth.verify_pet_token(x_tok):
            return True
        return self._is_authenticated()

    def _pet_cors_headers(self) -> list[tuple[str, str]]:
        origin = str(self.headers.get("Origin") or "").strip()
        if origin and (
            origin == "null"
            or origin.startswith(("http://127.0.0.1", "http://localhost", "file://", "app://"))
        ):
            return [
                ("Access-Control-Allow-Origin", origin),
                ("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Pet-Token, X-Requested-With"),
                ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
                ("Vary", "Origin"),
            ]
        return []

    def do_OPTIONS(self) -> None:
        hdrs = self._pet_cors_headers()
        self._send_headers_common(204, "text/plain; charset=utf-8", 0, hdrs)

    def _check_csrf(self) -> bool:
        return (self.headers.get(_CSRF_HEADER) or "").strip() == _CSRF_VALUE

    def _read_json_body(self, max_bytes: int | None = None) -> dict[str, Any]:
        limit = _MAX_BODY_BYTES if max_bytes is None else int(max_bytes)
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise ValueError("无效的 Content-Length") from None
        if length < 0 or length > limit:
            raise ValueError("请求体过大")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("JSON 格式解析失败") from None
        if not isinstance(parsed, dict):
            raise ValueError("请求体必须为 JSON 对象")
        return parsed

    def _send_headers_common(self, status: int, content_type: str, length: int, extra_headers: list[tuple[str, str]] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "same-origin")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()

    def _send_json(self, status: int, data: dict[str, Any], *, extra_headers: list[tuple[str, str]] | None = None) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        hdrs = [("Cache-Control", "no-store")]
        if extra_headers:
            hdrs.extend(extra_headers)
        self._send_headers_common(status, "application/json; charset=utf-8", len(raw), hdrs)
        self.wfile.write(raw)

    def _send_bytes(self, status: int, data: bytes, content_type: str, *, cache_control: str = "no-store") -> None:
        self._send_headers_common(status, content_type, len(data), [("Cache-Control", cache_control)])
        self.wfile.write(data)

    def _make_session_cookie(self, token: str, *, max_age: int = _SESSION_TTL) -> str:
        c = http_cookies.SimpleCookie()
        c[_COOKIE_NAME] = token
        c[_COOKIE_NAME]["path"] = self.server.base_path or "/"
        c[_COOKIE_NAME]["httponly"] = True
        c[_COOKIE_NAME]["samesite"] = "Lax"
        c[_COOKIE_NAME]["max-age"] = str(max_age)
        if (self.headers.get("X-Forwarded-Proto") or "").lower() == "https":
            c[_COOKIE_NAME]["secure"] = True
        return c[_COOKIE_NAME].OutputString()

    def _require_auth(self, *, write: bool = False) -> bool:
        if write and not self._check_csrf():
            self._send_json(403, {"ok": False, "error": "缺少 CSRF 防护请求头"})
            return False
        if not self._is_authenticated():
            self._send_json(401, {"ok": False, "error": "未登录或会话已过期"})
            return False
        return True

    # ── HTTP Method Dispatch ─────────────────────────────────
    def do_GET(self) -> None:
        try:
            self._dispatch("GET")
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            log.exception("admin GET error: %s", exc)
            self._send_json(500, {"ok": False, "error": f"服务器内部错误：{type(exc).__name__}"})

    def do_POST(self) -> None:
        try:
            self._dispatch("POST")
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            log.exception("admin POST error: %s", exc)
            self._send_json(500, {"ok": False, "error": f"服务器内部错误：{type(exc).__name__}"})

    def do_PUT(self) -> None:
        try:
            self._dispatch("PUT")
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            log.exception("admin PUT error: %s", exc)
            self._send_json(500, {"ok": False, "error": f"服务器内部错误：{type(exc).__name__}"})

    def do_PATCH(self) -> None:
        try:
            self._dispatch("PATCH")
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            log.exception("admin PATCH error: %s", exc)
            self._send_json(500, {"ok": False, "error": f"服务器内部错误：{type(exc).__name__}"})

    def do_DELETE(self) -> None:
        try:
            self._dispatch("DELETE")
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            log.exception("admin DELETE error: %s", exc)
            self._send_json(500, {"ok": False, "error": f"服务器内部错误：{type(exc).__name__}"})

    # ── Router ───────────────────────────────────────────────
    def _dispatch(self, method: str) -> None:
        path, qs = self._route_path()
        bot = self.server.bot

        # Public assets & SPA shell
        if method == "GET" and path in {"/", "/index.html"}:
            if not _UI_HTML_PATH.is_file():
                self._send_json(500, {"ok": False, "error": "缺少 admin_ui.html 界面文件"})
                return
            html_str = _UI_HTML_PATH.read_text(encoding="utf-8")
            bp_json = json.dumps(self.server.base_path)
            html_str = html_str.replace("__CHAICHAI_BASE_PATH__", bp_json)
            self._send_bytes(200, html_str.encode("utf-8"), "text/html; charset=utf-8")
            return

        if method == "GET" and path == "/api/avatar":
            if not _AVATAR_PATH.is_file():
                self._send_json(404, {"ok": False, "error": "avatar not found"})
                return
            raw = _AVATAR_PATH.read_bytes()
            if raw.startswith(b"\x89PNG"):
                ctype = "image/png"
            elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
                ctype = "image/webp"
            else:
                ctype = "image/jpeg"
            etag = f'"{hashlib.md5(raw).hexdigest()[:16]}"'
            if (self.headers.get("If-None-Match") or "").strip() == etag:
                self._send_headers_common(304, ctype, 0, [("ETag", etag), ("Cache-Control", "no-cache")])
                return
            self._send_headers_common(200, ctype, len(raw), [("ETag", etag), ("Cache-Control", "no-cache")])
            self.wfile.write(raw)
            return

        # Auth endpoints
        if method == "GET" and path == "/api/auth/status":
            self._send_json(
                200,
                {
                    "ok": True,
                    "authenticated": self._is_authenticated(),
                    "needs_setup": self.server.auth.needs_setup(),
                    "password_source": self.server.auth.password_source(),
                    "bot_name": bot.config.bot_name,
                    "base_path": self.server.base_path,
                },
            )
            return

        if method == "POST" and path == "/api/auth/setup":
            if not self._check_csrf():
                self._send_json(403, {"ok": False, "error": "缺少 CSRF 防护请求头"})
                return
            body = self._read_json_body()
            self.server.auth.setup_password(body.get("password", ""))
            tok = self.server.auth.issue_token()
            self._send_json(200, {"ok": True}, extra_headers=[("Set-Cookie", self._make_session_cookie(tok))])
            return

        if method == "POST" and path == "/api/auth/login":
            if not self._check_csrf():
                self._send_json(403, {"ok": False, "error": "缺少 CSRF 防护请求头"})
                return
            ip = self._client_ip()
            if not self.server.auth.check_rate_limit(ip):
                self._send_json(429, {"ok": False, "error": "失败次数过多，请 5 分钟后再试"})
                return
            body = self._read_json_body()
            if self.server.auth.needs_setup():
                self._send_json(400, {"ok": False, "error": "尚未初始化管理密码，请先设置密码"})
                return
            if not self.server.auth.verify_password(body.get("password", "")):
                self.server.auth.note_failure(ip)
                self._send_json(401, {"ok": False, "error": "密码错误"})
                return
            self.server.auth.clear_failures(ip)
            tok = self.server.auth.issue_token()
            self._send_json(200, {"ok": True}, extra_headers=[("Set-Cookie", self._make_session_cookie(tok))])
            return

        if method == "POST" and path == "/api/auth/logout":
            if not self._check_csrf():
                self._send_json(403, {"ok": False, "error": "缺少 CSRF 防护请求头"})
                return
            self._send_json(200, {"ok": True}, extra_headers=[("Set-Cookie", self._make_session_cookie("", max_age=0))])
            return

        if method == "POST" and path == "/api/auth/password":
            if not self._require_auth(write=True):
                return
            body = self._read_json_body()
            self.server.auth.change_password(body.get("old_password", ""), body.get("new_password", ""))
            self._send_json(200, {"ok": True, "message": "管理密码已更新"})
            return

        # ── Desktop Pet Companion APIs (/api/pet/*) ──────────
        if path.startswith("/api/pet/") and path not in {"/api/pet/token-info", "/api/pet/token-rotate"}:
            cors = self._pet_cors_headers()
            if method == "POST" and path == "/api/pet/pair":
                ip = self._client_ip()
                if not self.server.auth.check_rate_limit(ip):
                    self._send_json(429, {"ok": False, "error": "失败次数过多，请 5 分钟后再试"}, extra_headers=cors)
                    return
                body = self._read_json_body()
                if self.server.auth.needs_setup():
                    self._send_json(400, {"ok": False, "error": "服务端尚未初始化后台密码，请先在网页后台设置密码"}, extra_headers=cors)
                    return
                if not self.server.auth.verify_password(body.get("password", "")):
                    self.server.auth.note_failure(ip)
                    self._send_json(401, {"ok": False, "error": "管理密码错误"}, extra_headers=cors)
                    return
                self.server.auth.clear_failures(ip)
                pet_tok = self.server.auth.get_or_create_pet_token()
                self._send_json(
                    200,
                    {"ok": True, "pet_token": pet_tok, "status": bot.pet_status()},
                    extra_headers=cors,
                )
                return

            if not self._is_pet_authenticated():
                self._send_json(401, {"ok": False, "error": "桌宠令牌无效或未配对，请重新连接"}, extra_headers=cors)
                return

            if method == "GET" and path == "/api/pet/status":
                pid = (qs.get("persona_id") or [""])[0].strip() or None
                self._send_json(200, {"ok": True, **bot.pet_status(persona_id=pid)}, extra_headers=cors)
                return

            if method == "POST" and path == "/api/pet/chat":
                body = self._read_json_body(max_bytes=4 * 1024 * 1024)
                res = bot.pet_chat(
                    str(body.get("message") or ""),
                    history=body.get("history") if isinstance(body.get("history"), list) else None,
                    persona_id=(str(body.get("persona_id") or "").strip() or None),
                    use_web=bool(body.get("use_web", True)),
                    force_web=bool(body.get("force_web", False)),
                    image_data_url=str(body.get("image_data_url") or ""),
                )
                self._send_json(200, res, extra_headers=cors)
                return

            if method == "POST" and path == "/api/pet/persona":
                body = self._read_json_body()
                pid = str(body.get("persona_id") or "").strip()
                if not pid:
                    raise ValueError("缺少 persona_id")
                p = bot.runtime.get_persona(pid)
                if not p:
                    raise ValueError(f"未找到人设：{pid}")
                if bool(body.get("sync_global", False)):
                    bot.runtime.set_active_persona(pid)
                self._send_json(200, {"ok": True, "persona": {"id": p["id"], "name": p["name"]}}, extra_headers=cors)
                return

            if method == "POST" and path == "/api/pet/interact":
                body = self._read_json_body()
                res = bot.pet_interact(
                    str(body.get("action") or "pet"),
                    persona_id=(str(body.get("persona_id") or "").strip() or None),
                )
                self._send_json(200, res, extra_headers=cors)
                return

            if method == "POST" and path == "/api/pet/skill-run":
                body = self._read_json_body()
                sid = int(body.get("skill_id") or 0)
                slug = str(body.get("slug") or "").strip()
                sk = bot.storage.get_installed_skill(sid) if sid > 0 else (bot.skill_brain.find_skill_by_name(slug, chat_id=0) if slug else None)
                if not sk:
                    raise ValueError("未找到指定 Skill")
                user_input = str(body.get("input") or "").strip()
                if not user_input:
                    raise ValueError("请输入要交给该 Skill 处理的内容")
                pid = str(body.get("persona_id") or "").strip() or None
                persona = bot._effective_persona(persona_id_override=pid)
                res = bot.skill_brain.invoke_skill(
                    sk,
                    user_input,
                    persona_prompt=str((persona or {}).get("tone_prompt") or ""),
                    speaker_name="桌面主人",
                )
                self._send_json(200, res, extra_headers=cors)
                return

            self._send_json(404, {"ok": False, "error": "未知的桌宠接口"}, extra_headers=cors)
            return

        # Protected APIs
        if not self._require_auth(write=(method != "GET")):
            return

        if method == "GET" and path == "/api/pet/token-info":
            tok = self.server.auth.get_or_create_pet_token()
            self._send_json(200, {"ok": True, "pet_token": tok, "base_path": self.server.base_path})
            return

        if method == "POST" and path == "/api/pet/token-rotate":
            tok = self.server.auth.rotate_pet_token()
            self._send_json(200, {"ok": True, "pet_token": tok, "message": "桌宠配对令牌已重置，旧桌宠需重新填入新令牌"})
            return

        # ── 1. Overview ──────────────────────────────────────
        if method == "GET" and path == "/api/overview":
            today = bot.storage.day_key()
            stats = bot.storage.collect_day_stats(today)
            stats_clean = {k: v for k, v in stats.items() if k != "texts"}
            trend = bot.storage.last_n_days_summary(7)
            persona = bot.runtime.get_persona()
            kb_files = sorted(bot.config.knowledge_dir.glob("*.md")) if bot.config.knowledge_dir.is_dir() else []
            faqs = bot.storage.list_faqs()
            groups = bot.storage.list_chat_settings()
            rules = bot.storage.list_keyword_rules()
            open_fb = bot.storage.list_open_feedback(limit=50)
            self._send_json(
                200,
                {
                    "ok": True,
                    "runtime": {
                        "bot_name": bot.config.bot_name,
                        "bot_username": bot.bot_username,
                        "bot_id": bot.bot_id,
                        "token_configured": bool(bot.config.bot_token),
                        "polling_active": bot.polling_active,
                        "admin_only": bot.admin_only,
                        "started_at": bot.started_at,
                        "uptime_sec": int(time.time() - bot.started_at),
                        "last_poll_ok_at": bot.last_poll_ok_at,
                        "last_poll_error": bot.last_poll_error,
                        "llm_ready": bot.llm.ready,
                        "llm_model": bot.config.llm_model,
                        "web_provider": bot.web.active_provider,
                                                "image_enabled": bot.image_gen.enabled,
                        "image_ready": bot.image_gen.ready,
                        "image_model": bot.runtime.get_all().get("image_model", ""),
                        "kb_chunks": bot.kb.chunk_count,
                        "kb_fts5": bot.kb._has_fts5,
                        "kb_files": len(kb_files),
                        "faq_count": len(faqs),
                        "group_count": len(groups),
                        "rule_count": len(rules),
                        "skill_count": len(bot.storage.list_learned_commands(chat_id=None, enabled_only=False)),
                        "open_feedback_count": len(open_fb),
                        "active_persona": {"id": persona.get("id"), "name": persona.get("name"), "subtitle": persona.get("subtitle", "")},
                    },
                    "today": stats_clean,
                    "trend_7d": trend,
                    "recent_feedbacks": open_fb[:6],
                    "recent_songs": [],
                    "recent_images": bot.storage.recent_images(limit=6),
                },
            )
            return

        # ── 2. Global Settings & Export/Import ───────────────
        if method == "GET" and path == "/api/settings":
            self._send_json(200, {"ok": True, "settings": bot.runtime.get_public()})
            return

        if method in {"PATCH", "PUT"} and path == "/api/settings":
            body = self._read_json_body()
            changed = bot.runtime.update(body)
            bot.reload_runtime()
            self._send_json(200, {"ok": True, "changed": changed, "settings": bot.runtime.get_public()})
            return

        if method == "GET" and path == "/api/settings/export":
            self._send_json(200, {"ok": True, "bundle": bot.runtime.export_safe_bundle()})
            return

        if method == "POST" and path == "/api/settings/import":
            body = self._read_json_body()
            bundle = body.get("bundle") if isinstance(body.get("bundle"), dict) else body
            counts = bot.runtime.import_safe_bundle(bundle)
            bot.reload_runtime()
            self._send_json(200, {"ok": True, "imported": counts})
            return

        if method == "POST" and path == "/api/web-search/test":
            body = self._read_json_body()
            q = str(body.get("query") or "").strip()
            if not q:
                raise ValueError("请输入要测试的搜索关键词或软件名")
            t0 = time.time()
            results, pages = bot.web.smart_search(q, deep_read=bool(body.get("deep_read", False)))
            elapsed_ms = int((time.time() - t0) * 1000)
            self._send_json(
                200,
                {
                    "ok": True,
                    "provider": bot.web.active_provider,
                    "elapsed_ms": elapsed_ms,
                    "analysis": analyze_search_query(q),
                    "results": [{"title": r.title, "url": r.url, "snippet": r.snippet, "source": r.source} for r in results],
                    "pages": [{"title": p.title, "url": p.url, "content": p.content[:600]} for p in pages],
                },
            )
            return

        # ── 3. Personas ──────────────────────────────────────
        if method == "GET" and path == "/api/personas":
            self._send_json(200, {"ok": True, "personas": bot.runtime.list_personas()})
            return

        if method == "POST" and path == "/api/personas":
            body = self._read_json_body()
            p = bot.runtime.upsert_persona(body)
            self._send_json(200, {"ok": True, "persona": p, "personas": bot.runtime.list_personas()})
            return

        m_p_act = re.fullmatch(r"/api/personas/([a-zA-Z0-9_-]+)/activate", path)
        if method == "POST" and m_p_act:
            p = bot.runtime.set_active_persona(m_p_act.group(1))
            bot.reload_runtime()
            self._send_json(200, {"ok": True, "active": p, "personas": bot.runtime.list_personas()})
            return

        m_p_del = re.fullmatch(r"/api/personas/([a-zA-Z0-9_-]+)", path)
        if method == "DELETE" and m_p_del:
            bot.runtime.delete_persona(m_p_del.group(1))
            bot.reload_runtime()
            self._send_json(200, {"ok": True, "personas": bot.runtime.list_personas()})
            return

        # ── 4. Prompts & Version Snapshots ───────────────────
        if method == "GET" and path == "/api/prompts":
            self._send_json(200, {"ok": True, "prompts": bot.runtime.list_prompts()})
            return

        m_pv_get = re.fullmatch(r"/api/prompts/version/(\d+)", path)
        if method == "GET" and m_pv_get:
            vid = int(m_pv_get.group(1))
            with bot.storage.connect() as c:
                row = c.execute("SELECT * FROM prompt_versions WHERE id=?", (vid,)).fetchone()
            if not row:
                self._send_json(404, {"ok": False, "error": "找不到该历史快照"})
                return
            self._send_json(200, {"ok": True, "version": dict(row)})
            return

        m_pv_res = re.fullmatch(r"/api/prompts/restore/(\d+)", path)
        if method == "POST" and m_pv_res:
            key, content = bot.runtime.restore_prompt_version(int(m_pv_res.group(1)))
            self._send_json(200, {"ok": True, "key": key, "content": content, "prompts": bot.runtime.list_prompts()})
            return

        m_p_rst = re.fullmatch(r"/api/prompts/([a-z_]+)/reset", path)
        if method == "POST" and m_p_rst:
            content = bot.runtime.reset_prompt(m_p_rst.group(1))
            self._send_json(200, {"ok": True, "content": content, "prompts": bot.runtime.list_prompts()})
            return

        m_p_put = re.fullmatch(r"/api/prompts/([a-z_]+)", path)
        if method == "PUT" and m_p_put:
            body = self._read_json_body()
            bot.runtime.save_prompt(m_p_put.group(1), body.get("content", ""), note=str(body.get("note") or ""))
            self._send_json(200, {"ok": True, "prompts": bot.runtime.list_prompts()})
            return

        # ── 5. Knowledge Base Files, FAQs & Search ───────────
        if method == "GET" and path == "/api/kb/files":
            kb_dir = bot.config.knowledge_dir
            files = [_kb_file_meta(p) for p in sorted(kb_dir.glob("*.md"))] if kb_dir.is_dir() else []
            self._send_json(200, {"ok": True, "files": files, "chunks": bot.kb.chunk_count, "fts5": bot.kb._has_fts5})
            return

        if method == "POST" and path == "/api/kb/files":
            body = self._read_json_body()
            name = str(body.get("name") or "").strip()
            if name and not name.endswith(".md"):
                name += ".md"
            target = _safe_kb_path(bot.config.knowledge_dir, name)
            if target.exists():
                raise ValueError(f"文件 {target.name} 已存在，请更换文件名或直接编辑")
            content = str(body.get("content") or "").strip()
            if not content:
                raise ValueError("文档内容不能为空")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content + "\n", encoding="utf-8")
            chunks = bot.kb.rebuild()
            self._send_json(200, {"ok": True, "file": _kb_file_meta(target), "chunks": chunks})
            return

        m_kb_f = re.fullmatch(r"/api/kb/files/([^/]+)", path)
        if m_kb_f:
            target = _safe_kb_path(bot.config.knowledge_dir, m_kb_f.group(1))
            if method == "GET":
                if not target.is_file():
                    self._send_json(404, {"ok": False, "error": "文档不存在"})
                    return
                self._send_json(
                    200,
                    {"ok": True, "meta": _kb_file_meta(target), "content": target.read_text(encoding="utf-8", errors="replace")},
                )
                return
            if method == "PUT":
                body = self._read_json_body()
                content = str(body.get("content") or "")
                if not content.strip():
                    raise ValueError("文档内容不能为空")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content.rstrip() + "\n", encoding="utf-8")
                chunks = bot.kb.rebuild()
                self._send_json(200, {"ok": True, "meta": _kb_file_meta(target), "chunks": chunks})
                return
            if method == "DELETE":
                if not target.is_file():
                    self._send_json(404, {"ok": False, "error": "文档不存在"})
                    return
                target.unlink()
                chunks = bot.kb.rebuild()
                self._send_json(200, {"ok": True, "chunks": chunks})
                return

        if method == "GET" and path == "/api/kb/faqs":
            self._send_json(200, {"ok": True, "faqs": bot.storage.list_faqs()})
            return

        if method == "POST" and path == "/api/kb/faqs":
            body = self._read_json_body()
            app = str(body.get("app") or "general").strip().lower()
            if app not in {"general", "custom"}:
                app = "general"
            title = str(body.get("title") or "").strip()
            content = str(body.get("content") or "").strip()
            tags = str(body.get("tags") or "").strip()
            if not title or not content:
                raise ValueError("标题和回答内容不能为空")
            fid = bot.storage.add_faq(app=app, title=title, content=content, tags=tags, created_by=0)
            chunks = bot.kb.rebuild()
            self._send_json(200, {"ok": True, "id": fid, "chunks": chunks, "faqs": bot.storage.list_faqs()})
            return

        m_faq_id = re.fullmatch(r"/api/kb/faqs/(\d+)", path)
        if m_faq_id:
            fid = int(m_faq_id.group(1))
            if method == "PUT":
                body = self._read_json_body()
                app = str(body.get("app") or "general").strip().lower()
                if app not in {"general", "custom"}:
                    app = "general"
                title = str(body.get("title") or "").strip()
                content = str(body.get("content") or "").strip()
                tags = str(body.get("tags") or "").strip()
                if not title or not content:
                    raise ValueError("标题和回答内容不能为空")
                ok = bot.storage.update_faq(fid, app=app, title=title, content=content, tags=tags)
                chunks = bot.kb.rebuild() if ok else bot.kb.chunk_count
                self._send_json(200, {"ok": ok, "chunks": chunks, "faqs": bot.storage.list_faqs()})
                return
            if method == "DELETE":
                ok = bot.storage.delete_faq(fid)
                chunks = bot.kb.rebuild() if ok else bot.kb.chunk_count
                self._send_json(200, {"ok": ok, "chunks": chunks, "faqs": bot.storage.list_faqs()})
                return

        if method == "POST" and path == "/api/kb/reload":
            chunks = bot.kb.rebuild()
            self._send_json(200, {"ok": True, "chunks": chunks, "fts5": bot.kb._has_fts5})
            return

        if method == "GET" and path == "/api/kb/auto-learn":
            rt = bot.runtime.get_all()
            src_doc = bot.kb.knowledge_dir / "custom_auto_kb.md"
            src_info = None
            if src_doc.is_file():
                st = src_doc.stat()
                src_info = {"name": src_doc.name, "size": int(st.st_size), "mtime": int(st.st_mtime)}
            self._send_json(
                200,
                {
                    "ok": True,
                    "config": {
                        "auto_learn_enabled": bool(rt.get("auto_learn_enabled", True)),
                        "auto_learn_mode": str(rt.get("auto_learn_mode") or "auto"),
                        "auto_learn_notify_dm": bool(rt.get("auto_learn_notify_dm", True)),
                        "auto_learn_min_answer_chars": int(rt.get("auto_learn_min_answer_chars", 8) or 8),
                    },
                    "source_doc": src_info,
                    "items": bot.storage.list_learned_items(limit=80),
                },
            )
            return

        if method == "POST" and path == "/api/kb/auto-learn/config":
            body = self._read_json_body()
            patch: dict = {}
            if "auto_learn_enabled" in body:
                patch["auto_learn_enabled"] = bool(body["auto_learn_enabled"])
            if "auto_learn_mode" in body:
                m = str(body["auto_learn_mode"] or "auto").strip().lower()
                if m not in {"auto", "review"}:
                    raise ValueError("mode 仅支持 auto 或 review")
                patch["auto_learn_mode"] = m
            if "auto_learn_notify_dm" in body:
                patch["auto_learn_notify_dm"] = bool(body["auto_learn_notify_dm"])
            if "auto_learn_min_answer_chars" in body:
                patch["auto_learn_min_answer_chars"] = max(4, min(60, int(body["auto_learn_min_answer_chars"] or 8)))
            if patch:
                bot.runtime.update(patch)
                bot.reload_runtime()
            rt = bot.runtime.get_all()
            self._send_json(
                200,
                {
                    "ok": True,
                    "config": {
                        "auto_learn_enabled": bool(rt.get("auto_learn_enabled", True)),
                        "auto_learn_mode": str(rt.get("auto_learn_mode") or "auto"),
                        "auto_learn_notify_dm": bool(rt.get("auto_learn_notify_dm", True)),
                        "auto_learn_min_answer_chars": int(rt.get("auto_learn_min_answer_chars", 8) or 8),
                    },
                },
            )
            return

        m_al = re.fullmatch(r"/api/kb/auto-learn/(\d+)/(approve|revoke|ignore|delete)", path)
        if method == "POST" and m_al:
            res = bot.apply_learned_action(int(m_al.group(1)), m_al.group(2))
            if not res.get("ok"):
                raise ValueError(str(res.get("error") or "操作失败"))
            self._send_json(
                200,
                {
                    "ok": True,
                    "chunks": res.get("chunks", bot.kb.chunk_count),
                    "items": bot.storage.list_learned_items(limit=80),
                    "faqs": bot.storage.list_faqs(),
                },
            )
            return

        if method == "POST" and path == "/api/kb/search":
            body = self._read_json_body()
            q = str(body.get("query") or "").strip()
            top_k = max(1, min(15, int(body.get("top_k") or 6)))
            app_filter = str(body.get("app") or "").strip().lower() or None
            if app_filter == "all":
                app_filter = None
            if q:
                raw_hits = bot.kb.search(q, top_k=top_k * 3 if app_filter else top_k, app_hint=app_filter)
                hits = [h for h in raw_hits if h.app == app_filter][:top_k] if app_filter else raw_hits[:top_k]
            else:
                hits = []
            self._send_json(
                200,
                {
                    "ok": True,
                    "hits": [
                        {
                            "app": h.app,
                            "source": h.source,
                            "doc_title": h.doc_title,
                            "section": h.section,
                            "score": h.score,
                            "content": h.content,
                        }
                        for h in hits
                    ],
                },
            )
            return

        # ── 6. Groups & Keyword/Moderation Rules ─────────────
        if method == "GET" and path == "/api/groups":
            self._send_json(200, {"ok": True, "groups": bot.storage.list_chat_settings()})
            return

        if method == "POST" and path == "/api/groups/import-history":
            body = self._read_json_body(max_bytes=4 * 1024 * 1024)
            raw_cid = str(body.get("chat_id") or "").strip()
            cid = 0
            if raw_cid and raw_cid.lstrip("-").isdigit() and raw_cid != "-":
                cid = int(raw_cid)
            else:
                raw_id_s = str(body.get("raw_id") or "").strip()
                ctype = str(body.get("chat_type") or "").strip().lower()
                if raw_id_s and raw_id_s.lstrip("-").isdigit() and raw_id_s != "-":
                    num = int(raw_id_s)
                    if num < 0:
                        cid = num
                    elif "supergroup" in ctype or "channel" in ctype:
                        cid = int(f"-100{num}")
                    elif "group" in ctype:
                        cid = -num
                    else:
                        cid = num
            if not cid:
                raise ValueError("未能识别目标群组 Chat ID，请在下拉框中手动选择群组")
            existing_title = str(bot.storage.get_chat_settings(cid).get("title") or "")
            chat_title = str(body.get("chat_title") or "").strip() or existing_title
            rows = body.get("messages")
            res = bot.storage.bulk_import_messages(
                chat_id=cid,
                chat_title=chat_title,
                rows=rows if isinstance(rows, list) else [],
                owner_ids=bot.config.owner_tg_ids,
                bot_id=bot.bot_id,
                anon_admin_name=bot.config.anon_admin_name,
            )
            self._send_json(200, {"ok": True, **res})
            return

        m_grp = re.fullmatch(r"/api/groups/(-?\d+)", path)
        if m_grp:
            cid = int(m_grp.group(1))
            if method == "PUT":
                body = self._read_json_body()
                prev_mode = str(bot.storage.get_chat_settings(cid).get("group_mode") or "general")
                saved = bot.storage.upsert_chat_settings(cid, body)
                if saved.get("muted") or saved.get("group_mode") != "official":
                    bot._cancel_owner_timers_for_chat(cid)
                if cid < 0 and (saved.get("group_mode") != prev_mode or "group_mode" in body):
                    bot.sync_group_command_menu(cid, is_official=(saved.get("group_mode") == "official"))
                extra_out: dict[str, Any] = {}
                if "bone_allowed" in body and cid < 0:
                    cur_raw = str(bot.runtime.get_all().get("bone_allowed_chat_ids") or "")
                    cur_ids = sorted(bot._parse_id_set(cur_raw))
                    id_set = set(cur_ids)
                    if bool(body["bone_allowed"]):
                        id_set.add(cid)
                    else:
                        id_set.discard(cid)
                    new_csv = ",".join(str(x) for x in sorted(id_set))
                    bot.runtime.update({"bone_allowed_chat_ids": new_csv})
                    bot.reload_runtime()
                    extra_out["bone_allowed_chat_ids"] = new_csv
                self._send_json(200, {"ok": True, "group": saved, "groups": bot.storage.list_chat_settings(), **extra_out})
                return
            if method == "DELETE":
                ok = bot.storage.delete_chat_settings(cid)
                self._send_json(200, {"ok": ok, "groups": bot.storage.list_chat_settings()})
                return

        if method == "GET" and path == "/api/rules":
            self._send_json(200, {"ok": True, "rules": bot.storage.list_keyword_rules()})
            return

        if method == "POST" and path == "/api/rules":
            body = self._read_json_body()
            if str(body.get("match_mode") or "") == "regex":
                try:
                    re.compile(str(body.get("pattern") or ""))
                except re.error as exc:
                    raise ValueError(f"正则表达式语法有误：{exc}") from None
            rule = bot.storage.upsert_keyword_rule(body)
            self._send_json(200, {"ok": True, "rule": rule, "rules": bot.storage.list_keyword_rules()})
            return

        if method == "POST" and path == "/api/rules/install-presets":
            body = self._read_json_body()
            cid = int(body.get("chat_id") or 0)
            added = bot.storage.install_default_keyword_presets([], chat_id=cid)
            self._send_json(200, {"ok": True, "added": added, "rules": bot.storage.list_keyword_rules()})
            return

        m_rule = re.fullmatch(r"/api/rules/(\d+)", path)
        if m_rule:
            rid = int(m_rule.group(1))
            if method == "PUT":
                body = self._read_json_body()
                if str(body.get("match_mode") or "") == "regex":
                    try:
                        re.compile(str(body.get("pattern") or ""))
                    except re.error as exc:
                        raise ValueError(f"正则表达式语法有误：{exc}") from None
                body["id"] = rid
                rule = bot.storage.upsert_keyword_rule(body)
                self._send_json(200, {"ok": True, "rule": rule, "rules": bot.storage.list_keyword_rules()})
                return
            if method == "DELETE":
                ok = bot.storage.delete_keyword_rule(rid)
                self._send_json(200, {"ok": ok, "rules": bot.storage.list_keyword_rules()})
                return

        if method == "GET" and path == "/api/skills":
            self._send_json(
                200,
                {"ok": True, "skills": bot.storage.list_learned_commands(chat_id=None, enabled_only=False)},
            )
            return

        # ── Skill Brain (SKILL.md 安装、升级、管理、学习调用与全脑融合蒸馏) ──
        def _skill_brain_snapshot() -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
            raw_skills = bot.storage.list_installed_skills(chat_id=None, enabled_only=False, include_raw=False)
            annotated = [annotate_skill_update_status(s) for s in raw_skills]
            by_slug: dict[str, dict[str, Any]] = {}
            for s in annotated:
                k = str(s.get("slug") or "").lower()
                if k not in by_slug or int(s.get("scope_chat_id") or 0) == 0:
                    by_slug[k] = s
            presets_out = bot.skill_brain.list_presets()
            for p in presets_out:
                cur = by_slug.get(str(p.get("slug") or "").lower())
                p["installed"] = cur is not None
                p["installed_id"] = int(cur["id"]) if cur else 0
                p["installed_version"] = str(cur.get("source_version") or "") if cur else ""
                p["update_available"] = bool(cur and cur.get("update_available"))
            upd_cnt = sum(1 for s in annotated if s.get("update_available"))
            return annotated, presets_out, upd_cnt

        if method == "GET" and path == "/api/skill-brain/overview":
            skills, presets, updatable_count = _skill_brain_snapshot()
            brain = bot.storage.get_skill_brain_state(0)
            learned = bot.storage.list_learned_commands(chat_id=None, enabled_only=False)
            groups = bot.storage.list_chat_settings()
            self._send_json(
                200,
                {
                    "ok": True,
                    "skills": skills,
                    "brain": brain,
                    "presets": presets,
                    "updatable_count": updatable_count,
                    "learned_skills": learned,
                    "groups": groups,
                },
            )
            return

        if method == "POST" and path == "/api/skill-brain/check-updates":
            body = self._read_json_body()
            check_remote = bool(body.get("check_remote", True))
            report = bot.skill_brain.check_all_updates(check_remote=check_remote)
            skills, presets, updatable_count = _skill_brain_snapshot()
            report["skills"] = skills
            report["presets"] = presets
            report["updatable_count"] = max(updatable_count, int(report.get("updatable") or 0))
            self._send_json(200, report)
            return

        if method == "POST" and path == "/api/skill-brain/upgrade-all":
            body = self._read_json_body()
            res = bot.skill_brain.upgrade_all_skills(force=bool(body.get("force", False)))
            skills, presets, updatable_count = _skill_brain_snapshot()
            res["skills"] = skills
            res["presets"] = presets
            res["updatable_count"] = updatable_count
            self._send_json(200, res)
            return

        if method == "POST" and path == "/api/skill-brain/install/url":
            body = self._read_json_body()
            url = str(body.get("url") or "").strip()
            if not url:
                raise ValueError("请输入 GitHub 仓库、SKILL.md 或公网文档链接")
            res = bot.skill_brain.install_from_url(
                url,
                name=str(body.get("name") or "").strip(),
                activation_mode=str(body.get("activation_mode") or "").strip(),
                scope_chat_id=int(body.get("scope_chat_id") or 0),
                creator_name="管理员",
            )
            skills, presets, updatable_count = _skill_brain_snapshot()
            res["skills"] = skills
            res["presets"] = presets
            res["updatable_count"] = updatable_count
            self._send_json(200, res)
            return

        if method == "POST" and path == "/api/skill-brain/install/markdown":
            body = self._read_json_body()
            raw_md = str(body.get("raw_content") or body.get("markdown") or "").strip()
            if len(raw_md) < 10:
                raise ValueError("请粘贴至少 10 字的有效 SKILL.md / Markdown 规则内容")
            res = bot.skill_brain.install_from_markdown(
                raw_md,
                slug=str(body.get("slug") or "").strip(),
                name=str(body.get("name") or "").strip(),
                activation_mode=str(body.get("activation_mode") or "").strip(),
                scope_chat_id=int(body.get("scope_chat_id") or 0),
                priority=int(body.get("priority") or 60),
                source_type="markdown",
                creator_name="管理员",
            )
            skills, presets, updatable_count = _skill_brain_snapshot()
            res["skills"] = skills
            res["presets"] = presets
            res["updatable_count"] = updatable_count
            self._send_json(200, res)
            return

        if method == "POST" and path == "/api/skill-brain/install/preset":
            body = self._read_json_body()
            slug = str(body.get("slug") or "").strip()
            res = bot.skill_brain.install_preset(
                slug,
                scope_chat_id=int(body.get("scope_chat_id") or 0),
                creator_name="管理员",
            )
            skills, presets, updatable_count = _skill_brain_snapshot()
            res["skills"] = skills
            res["presets"] = presets
            res["updatable_count"] = updatable_count
            self._send_json(200, res)
            return

        if method == "POST" and path == "/api/skill-brain/install/presets-batch":
            body = self._read_json_body()
            slugs = body.get("slugs") or []
            if not isinstance(slugs, list) or not slugs:
                raise ValueError("请指定至少一个要安装的精选 Skill slug")
            scope_cid = int(body.get("scope_chat_id") or 0)
            installed_names: list[str] = []
            failed_items: list[dict[str, str]] = []
            for raw_slug in slugs[:24]:
                sl = str(raw_slug or "").strip()
                if not sl:
                    continue
                try:
                    r = bot.skill_brain.install_preset(sl, scope_chat_id=scope_cid, creator_name="管理员", auto_distill_brain=False)
                    installed_names.append(str(r["skill"]["name"]))
                except Exception as exc:
                    failed_items.append({"slug": sl, "error": str(exc)})
            brain = bot.skill_brain.distill_brain(scope_chat_id=scope_cid) if installed_names else bot.storage.get_skill_brain_state(0)
            skills, presets, updatable_count = _skill_brain_snapshot()
            self._send_json(
                200,
                {
                    "ok": True,
                    "installed_count": len(installed_names),
                    "installed_names": installed_names,
                    "failed": failed_items,
                    "brain": brain,
                    "skills": skills,
                    "presets": presets,
                    "updatable_count": updatable_count,
                },
            )
            return

        if method == "POST" and path == "/api/skill-brain/distill-brain":
            body = self._read_json_body()
            cid = int(body.get("scope_chat_id") or 0)
            brain = bot.skill_brain.distill_brain(scope_chat_id=cid)
            self._send_json(200, {"ok": True, "brain": brain})
            return

        m_sb_act = re.fullmatch(r"/api/skill-brain/skills/(\d+)/(distill|run|upgrade)", path)
        if m_sb_act and method == "POST":
            sid = int(m_sb_act.group(1))
            act = m_sb_act.group(2)
            body = self._read_json_body()
            if act == "upgrade":
                res = bot.skill_brain.upgrade_skill(sid, force=bool(body.get("force", False)))
                skills, presets, updatable_count = _skill_brain_snapshot()
                res["skills"] = skills
                res["presets"] = presets
                res["updatable_count"] = updatable_count
                self._send_json(200, res)
                return
            if act == "distill":
                res = bot.skill_brain.redistill_skill(sid, sync_url=bool(body.get("sync_url", False)))
                skills, presets, updatable_count = _skill_brain_snapshot()
                res["skills"] = skills
                res["presets"] = presets
                res["updatable_count"] = updatable_count
                self._send_json(200, res)
                return
            sk = bot.storage.get_installed_skill(sid)
            if not sk:
                raise ValueError("未找到该 Skill")
            user_input = str(body.get("input") or body.get("query") or "").strip()
            if not user_input:
                raise ValueError("请输入试跑测试内容")
            persona = bot.runtime.get_persona()
            res = bot.skill_brain.invoke_skill(
                sk,
                user_input,
                persona_prompt=str((persona or {}).get("tone_prompt") or ""),
                speaker_name="管理员试跑",
            )
            skills, presets, updatable_count = _skill_brain_snapshot()
            res["skills"] = skills
            res["presets"] = presets
            res["updatable_count"] = updatable_count
            self._send_json(200, res)
            return

        m_sb = re.fullmatch(r"/api/skill-brain/skills/(\d+)", path)
        if m_sb:
            sid = int(m_sb.group(1))
            if method == "GET":
                sk = bot.storage.get_installed_skill(sid)
                if not sk:
                    self._send_json(404, {"ok": False, "error": "Skill 不存在"})
                    return
                self._send_json(200, {"ok": True, "skill": annotate_skill_update_status(sk)})
                return
            if method == "PUT":
                cur = bot.storage.get_installed_skill(sid)
                if not cur:
                    raise ValueError("Skill 不存在")
                body = self._read_json_body()
                merged = dict(cur)
                for k in (
                    "name", "description", "category", "activation_mode", "scope_chat_id",
                    "distilled_summary", "distilled_playbook", "anti_patterns",
                    "trigger_keywords", "use_when", "needs_web", "priority", "enabled", "raw_content",
                ):
                    if k in body:
                        merged[k] = body[k]
                err = validate_skill_safety(str(merged.get("name") or ""), str(merged.get("distilled_playbook") or merged.get("raw_content") or "ok valid skill"))
                if err:
                    raise ValueError(err)
                merged["id"] = sid
                saved = bot.storage.upsert_installed_skill(merged)
                brain = bot.skill_brain.distill_brain(scope_chat_id=0)
                skills, presets, updatable_count = _skill_brain_snapshot()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "skill": annotate_skill_update_status(saved),
                        "brain": brain,
                        "skills": skills,
                        "presets": presets,
                        "updatable_count": updatable_count,
                    },
                )
                return
            if method == "DELETE":
                ok = bot.storage.delete_installed_skill(sid)
                brain = bot.skill_brain.distill_brain(scope_chat_id=0)
                skills, presets, updatable_count = _skill_brain_snapshot()
                self._send_json(
                    200,
                    {
                        "ok": ok,
                        "brain": brain,
                        "skills": skills,
                        "presets": presets,
                        "updatable_count": updatable_count,
                    },
                )
                return

        if method == "POST" and path == "/api/skills":
            body = self._read_json_body()
            tpl = str(body.get("prompt_template") or "").strip()
            em = str(body.get("exec_mode") or "ai_prompt")
            trig, aliases_csv = auto_derive_skill_meta(
                tpl,
                str(body.get("trigger") or ""),
                str(body.get("aliases") or ""),
                exec_mode=em,
            )
            err = validate_learned_skill(trig, tpl)
            if err:
                raise ValueError(err)
            saved = bot.storage.upsert_learned_command(
                chat_id=int(body.get("chat_id") or 0),
                trigger=trig,
                aliases=aliases_csv,
                description=str(body.get("description") or tpl[:42]),
                exec_mode=str(body.get("exec_mode") or "ai_prompt"),
                prompt_template=tpl,
                search_query=str(body.get("search_query") or ""),
                creator_id=0,
                creator_name=str(body.get("creator_name") or "管理后台"),
                enabled=bool(body.get("enabled", True)),
            )
            self._send_json(
                200,
                {
                    "ok": True,
                    "skill": saved,
                    "skills": bot.storage.list_learned_commands(chat_id=None, enabled_only=False),
                },
            )
            return

        m_skill = re.fullmatch(r"/api/skills/(\d+)", path)
        if m_skill:
            sid = int(m_skill.group(1))
            if method == "PUT":
                body = self._read_json_body()
                tpl = str(body.get("prompt_template") or "").strip()
                em = str(body.get("exec_mode") or "ai_prompt")
                trig, aliases_csv = auto_derive_skill_meta(
                    tpl,
                    str(body.get("trigger") or ""),
                    str(body.get("aliases") or ""),
                    exec_mode=em,
                )
                err = validate_learned_skill(trig, tpl)
                if err:
                    raise ValueError(err)
                target_cid = int(body.get("chat_id") or 0)
                all_cur = bot.storage.list_learned_commands(chat_id=None, enabled_only=False)
                prev = next((x for x in all_cur if int(x.get("id") or 0) == sid), None)
                if prev and (int(prev.get("chat_id") or 0) != target_cid or str(prev.get("trigger") or "") != trig):
                    bot.storage.delete_learned_command(sid)
                saved = bot.storage.upsert_learned_command(
                    chat_id=target_cid,
                    trigger=trig,
                    aliases=aliases_csv,
                    description=str(body.get("description") or tpl[:42]),
                    exec_mode=str(body.get("exec_mode") or "ai_prompt"),
                    prompt_template=tpl,
                    search_query=str(body.get("search_query") or ""),
                    creator_id=int((prev or {}).get("creator_id") or 0),
                    creator_name=str(body.get("creator_name") or (prev or {}).get("creator_name") or "管理后台"),
                    enabled=bool(body.get("enabled", True)),
                )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "skill": saved,
                        "skills": bot.storage.list_learned_commands(chat_id=None, enabled_only=False),
                    },
                )
                return
            if method == "DELETE":
                ok = bot.storage.delete_learned_command(sid)
                self._send_json(
                    200,
                    {
                        "ok": ok,
                        "skills": bot.storage.list_learned_commands(chat_id=None, enabled_only=False),
                    },
                )
                return

        # ── 7. Image Generation & Music Logs/Tests ───────────
        if method == "GET" and path == "/api/image/presets":
            presets = [{"id": k, "label": v[0], "suffix": v[1]} for k, v in STYLE_PRESETS.items()]
            self._send_json(200, {"ok": True, "presets": presets})
            return

        if method == "GET" and path == "/api/image/mascot":
            got = bot.get_mascot_ref_image()
            if not got:
                self._send_json(404, {"ok": False, "error": "未找到柴柴参考图"})
                return
            raw, mime, _, _ = got
            self._send_bytes(200, raw, mime, cache_control="no-cache")
            return

        if method == "POST" and path == "/api/image/mascot":
            body = self._read_json_body(max_bytes=6 * 1024 * 1024)
            data_url = str(body.get("data_url") or "").strip()
            m = re.match(r"^data:image/(?:png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)$", data_url, re.I)
            if not m:
                raise ValueError("请上传有效的 JPG / PNG / WebP 图片")
            try:
                raw = base64.b64decode(re.sub(r"\s+", "", m.group(1)), validate=True)
            except Exception:
                raise ValueError("图片 Base64 解码失败") from None
            mime, size_b = bot.save_mascot_ref_image(raw)
            self._send_json(200, {"ok": True, "mime": mime, "bytes": size_b, "is_custom": True})
            return

        if method == "DELETE" and path == "/api/image/mascot":
            bot.reset_mascot_ref_image()
            self._send_json(200, {"ok": True, "is_custom": False})
            return

        if method == "POST" and path == "/api/image/test":
            body = self._read_json_body()
            prompt = str(body.get("prompt") or "").strip()
            if not prompt:
                raise ValueError("请输入测试画图描述")
            t0 = time.time()
            try:
                res = bot.image_gen.generate(
                    prompt,
                    style=str(body.get("style") or "") or None,
                    size=str(body.get("size") or "") or None,
                    quality=str(body.get("quality") or "") or None,
                    refine_override=body.get("refine") if "refine" in body else None,
                    refine_system_prompt=bot.runtime.get_prompt("image_prompt"),
                )
            except ImageGenError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            b64 = base64.b64encode(res.image_bytes).decode("ascii")
            self._send_json(
                200,
                {
                    "ok": True,
                    "data_url": f"data:{res.mime_type};base64,{b64}",
                    "model": res.model,
                    "size": res.size,
                    "style": res.style,
                    "used_ref": res.used_ref,
                    "final_prompt": res.final_prompt,
                    "elapsed_ms": int((time.time() - t0) * 1000),
                },
            )
            return

        if method == "GET" and path == "/api/image/logs":
            self._send_json(200, {"ok": True, "logs": bot.storage.recent_images(limit=50)})
            return

        # ── 8. Online Diagnostics & Playground ───────────────
        if method == "POST" and path == "/api/models":
            body = self._read_json_body()
            scope = str(body.get("scope") or "llm").strip().lower()
            rt = bot.runtime.get_all()
            raw_base = str(body.get("base_url") or "").strip()
            raw_key = str(body.get("api_key") or "").strip()
            raw_proxy = body.get("proxy_url")
            if "••••" in raw_key:
                raw_key = ""
            if scope == "image":
                base_url = raw_base or str(rt.get("image_base_url") or rt.get("llm_base_url") or "").strip()
                api_key = raw_key or str(rt.get("image_api_key") or rt.get("llm_api_key") or "").strip()
                proxy_url = str(
                    raw_proxy if (raw_proxy is not None and str(raw_proxy).strip())
                    else (rt.get("image_proxy_url") or rt.get("llm_proxy_url") or "")
                ).strip()
                prefer_img = True
            else:
                base_url = raw_base or str(rt.get("llm_base_url") or "").strip()
                api_key = raw_key or str(rt.get("llm_api_key") or "").strip()
                proxy_url = str(
                    raw_proxy if raw_proxy is not None else (rt.get("llm_proxy_url") or "")
                ).strip()
                prefer_img = False
            t0 = time.time()
            try:
                models, endpoint = fetch_available_models(
                    base_url, api_key, proxy_url=proxy_url, prefer_image=prefer_img, timeout_sec=18
                )
            except LLMError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "scope": scope,
                    "endpoint": endpoint,
                    "count": len(models),
                    "models": models,
                    "elapsed_ms": int((time.time() - t0) * 1000),
                },
            )
            return

        if method == "POST" and path == "/api/test/llm":
            t0 = time.time()
            try:
                reply = bot.llm.chat(
                    [{"role": "user", "content": "用一句话以柴犬柴柴的口吻打个招呼，不超过 25 字。"}],
                    temperature=0.3,
                    max_tokens=512,
                    timeout_sec=30,
                )
            except LLMError as exc:
                self._send_json(400, {"ok": False, "error": f"大模型连通失败：{exc}"})
                return
            self._send_json(
                200,
                {"ok": True, "model": bot.config.llm_model, "reply": reply, "elapsed_ms": int((time.time() - t0) * 1000)},
            )
            return

        if method == "POST" and path == "/api/test/web":
            body = self._read_json_body()
            q = str(body.get("query") or "Emby 302 直链原理").strip()
            t0 = time.time()
            results = bot.web.search(q)
            self._send_json(
                200,
                {
                    "ok": True,
                    "provider": bot.web.active_provider,
                    "elapsed_ms": int((time.time() - t0) * 1000),
                    "results": [{"title": r.title, "url": r.url, "snippet": r.snippet} for r in results],
                },
            )
            return

        if method == "POST" and path == "/api/test/qa":
            body = self._read_json_body()
            t0 = time.time()
            try:
                res = bot.test_qa(
                    str(body.get("query") or ""),
                    persona_id=str(body.get("persona_id") or "") or None,
                    use_web=bool(body.get("use_web", True)),
                )
            except LLMError as exc:
                self._send_json(400, {"ok": False, "error": f"大模型调用失败：{exc}"})
                return
            res["elapsed_ms"] = int((time.time() - t0) * 1000)
            self._send_json(200, {"ok": True, **res})
            return

        # ── 9. Feedback Pool & Daily Digests ─────────────────
        m_fb_act = re.fullmatch(r"/api/feedbacks/(\d+)/action", path)
        if method == "POST" and m_fb_act:
            fid = int(m_fb_act.group(1))
            item = bot.storage.get_feedback(fid)
            if not item:
                self._send_json(404, {"ok": False, "error": "找不到该反馈条目"})
                return
            body = self._read_json_body()
            action = str(body.get("action") or "").strip().lower()
            if action == "import":
                ok, info = bot.feedback.import_to_feedback_board(item)
                if not ok:
                    self._send_json(400, {"ok": False, "error": info})
                    return
                self._send_json(200, {"ok": True, "receipt": info, "item": bot.storage.get_feedback(fid)})
                return
            if action in {"read", "reviewed"}:
                bot.storage.mark_feedback_status(fid, "reviewed")
            elif action == "ignore":
                bot.storage.mark_feedback_status(fid, "ignored")
            elif action == "new":
                bot.storage.mark_feedback_status(fid, "new")
            else:
                raise ValueError("不支持的操作类型")
            self._send_json(200, {"ok": True, "item": bot.storage.get_feedback(fid)})
            return

        m_fb_del = re.fullmatch(r"/api/feedbacks/(\d+)", path)
        if method == "DELETE" and m_fb_del:
            ok = bot.storage.delete_feedback(int(m_fb_del.group(1)))
            self._send_json(200, {"ok": ok})
            return

        if method == "GET" and path == "/api/digests":
            self._send_json(
                200,
                {
                    "ok": True,
                    "digests": bot.storage.list_digests(limit=20),
                    "targets": bot.describe_digest_targets(),
                },
            )
            return

        m_dg_img = re.fullmatch(r"/api/digests/(\d{4}-\d{2}-\d{2})/image", path)
        if method == "GET" and m_dg_img:
            day = m_dg_img.group(1)
            loaded = bot._load_existing_digest_image(day)
            if loaded is None:
                self._send_json(404, {"ok": False, "error": "该日日报暂无配图"})
                return
            raw, mime, _ = loaded
            self._send_bytes(200, raw, mime, cache_control="no-cache")
            return

        if method == "POST" and path == "/api/digests/generate":
            body = self._read_json_body()
            day = str(body.get("day") or "").strip() or bot.storage.day_key()
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                raise ValueError("日期格式需为 YYYY-MM-DD")
            use_llm = bool(body.get("use_llm", True))
            rt = bot.runtime.get_all()
            with_image = bool(body["with_image"]) if "with_image" in body else bool(rt.get("digest_image_enabled", False))
            content, items, stats = bot.build_digest(day, use_llm=use_llm)
            img_path = None
            img_prompt = None
            img_err = ""
            if with_image:
                try:
                    img_path, img_prompt, _, _, _ = bot.generate_digest_image(day, stats)
                except ImageGenError as exc:
                    img_err = str(exc)
            bot.storage.save_digest(day, content, stats, image_path=img_path, image_prompt=img_prompt)
            self._send_json(
                200,
                {
                    "ok": True,
                    "day": day,
                    "content": content,
                    "items_count": len(items),
                    "has_image": bool(img_path or bot._load_existing_digest_image(day)),
                    "image_error": img_err,
                },
            )
            return

        if method == "POST" and path == "/api/digests/image":
            body = self._read_json_body()
            day = str(body.get("day") or "").strip() or bot.storage.day_key()
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                raise ValueError("日期格式需为 YYYY-MM-DD")
            t0 = time.time()
            try:
                img_path, img_prompt, _, _, _ = bot.generate_digest_image(
                    day,
                    style=str(body.get("style") or "") or None,
                    size=str(body.get("size") or "") or None,
                )
            except ImageGenError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            if not bot.storage.has_digest(day):
                content, _, stats = bot.build_digest(day, use_llm=False)
                bot.storage.save_digest(day, content, stats, image_path=img_path, image_prompt=img_prompt)
            self._send_json(
                200,
                {
                    "ok": True,
                    "day": day,
                    "image_prompt": img_prompt,
                    "elapsed_ms": int((time.time() - t0) * 1000),
                },
            )
            return

        if method == "POST" and path == "/api/digests/push":
            body = self._read_json_body()
            day = str(body.get("day") or "").strip() or bot.storage.day_key()
            raw_targets = body.get("target_chat_ids")
            if raw_targets is None and body.get("target_chat_id") not in (None, ""):
                raw_targets = [body.get("target_chat_id")]
            targets: list[int] = []
            if isinstance(raw_targets, list):
                for item in raw_targets:
                    s = str(item or "").strip()
                    if s and s.lstrip("-").isdigit() and s != "-":
                        cid = int(s)
                        if cid not in targets:
                            targets.append(cid)
            elif isinstance(raw_targets, (int, str)) and str(raw_targets).strip():
                for part in re.split(r"[,，;；\s]+", str(raw_targets).strip()):
                    if part and part.lstrip("-").isdigit() and part != "-":
                        cid = int(part)
                        if cid not in targets:
                            targets.append(cid)
            if not targets:
                targets = bot.get_digest_targets()
            if not targets:
                raise ValueError("尚未配置日报发送目标 Chat ID、群组订阅或 OWNER_TG_IDS，无法推送到 Telegram")
            if not bot.config.bot_token:
                raise ValueError("尚未配置 TELEGRAM_BOT_TOKEN，无法推送到 Telegram")
            with_image = bool(body["with_image"]) if "with_image" in body else None
            res = bot.push_daily_digest_to_targets(day, targets, with_image=with_image)
            if not res["sent"]:
                err_detail = res["failed"][0]["error"] if res["failed"] else "发送失败"
                self._send_json(400, {"ok": False, "error": f"日报推送失败：{err_detail}", **res})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "day": day,
                    "target_chat_id": res["sent"][0],
                    "sent": res["sent"],
                    "failed": res["failed"],
                    "has_image": res["has_image"],
                    "action_card_target": res["action_card_target"],
                },
            )
            return

        if method == "POST" and path in {"/api/recap/generate", "/api/recap/push"}:
            body = self._read_json_body()
            raw_cid = str(body.get("chat_id") or "").strip()
            scope_cid = int(raw_cid) if (raw_cid and raw_cid.lstrip("-").isdigit() and raw_cid != "-") else None
            scope_expr = str(body.get("scope") or "2h").strip()
            use_llm = bool(body.get("use_llm", True))
            day, hours, limit = bot._parse_recap_arg(scope_expr)
            content = str(body.get("content") or "").strip() if path == "/api/recap/push" else ""
            meta: dict = {}
            if not content:
                content, meta = bot.build_recap(
                    chat_id=scope_cid,
                    day=day,
                    hours=hours,
                    limit=limit,
                    use_llm=use_llm,
                )
            if path == "/api/recap/generate":
                self._send_json(200, {"ok": True, "content": content, "meta": meta})
                return
            if not bot.config.bot_token:
                raise ValueError("尚未配置 TELEGRAM_BOT_TOKEN，无法推送到 Telegram")
            raw_targets = body.get("target_chat_ids")
            targets: list[int] = []
            if isinstance(raw_targets, list):
                for item in raw_targets:
                    s = str(item or "").strip()
                    if s and s.lstrip("-").isdigit() and s != "-":
                        cid = int(s)
                        if cid not in targets:
                            targets.append(cid)
            elif isinstance(raw_targets, (int, str)) and str(raw_targets).strip():
                for part in re.split(r"[,，;；\s]+", str(raw_targets).strip()):
                    if part and part.lstrip("-").isdigit() and part != "-":
                        cid = int(part)
                        if cid not in targets:
                            targets.append(cid)
            if not targets:
                targets = [scope_cid] if scope_cid is not None else bot.get_digest_targets()
            if not targets:
                raise ValueError("请先选择要发送的群聊或私聊目标")
            sent: list[int] = []
            failed: list[dict] = []
            for cid in targets:
                try:
                    bot._send_long_html(cid, content, disable_preview=True)
                    sent.append(cid)
                except Exception as exc:
                    failed.append({"chat_id": cid, "error": str(exc)[:160]})
            if not sent:
                raise ValueError(f"发送失败：{failed[0]['error'] if failed else '未知错误'}")
            self._send_json(200, {"ok": True, "sent": sent, "failed": failed, "meta": meta})
            return

        if method == "POST" and path == "/api/progress/preview":
            body = self._read_json_body()
            rid = str(body.get("report_id") or "").strip()
            mode = str(body.get("mode") or "summary").strip().lower()
            bot.sync_progress_feed(auto_push=False)
            reports = bot.progress.list_reports(limit=16)
            rep = bot.progress.find_report(rid)
            if rep is None:
                raise ValueError("未找到对应的开发进度汇报")
            if mode == "full":
                content = bot.progress.render_full_html(rep)
            else:
                pid = str(bot._effective_persona().get("id") or "shiba_lively")
                content, _ = bot.progress.render_summary(rep, reports, persona_id=pid)
            self._send_json(200, {"ok": True, "report": rep.to_meta(), "mode": mode, "content": content})
            return

        if method == "POST" and path == "/api/progress/push":
            if not bot.config.bot_token:
                raise ValueError("尚未配置 TELEGRAM_BOT_TOKEN，无法推送到 Telegram")
            body = self._read_json_body()
            rid = str(body.get("report_id") or "").strip()
            mode = str(body.get("mode") or "summary").strip().lower()
            raw_targets = body.get("target_chat_ids")
            targets: list[int] = []
            if isinstance(raw_targets, list):
                for item in raw_targets:
                    s = str(item or "").strip()
                    if s and s.lstrip("-").isdigit() and s != "-":
                        cid = int(s)
                        if cid not in targets:
                            targets.append(cid)
            elif isinstance(raw_targets, (int, str)) and str(raw_targets).strip():
                for part in re.split(r"[,，;；\s]+", str(raw_targets).strip()):
                    if part and part.lstrip("-").isdigit() and part != "-":
                        cid = int(part)
                        if cid not in targets:
                            targets.append(cid)
            if not targets:
                targets = bot.get_progress_targets() or bot.get_digest_targets()
            res = bot.push_progress_report(rid, targets, mode=mode)
            if not res["sent"]:
                raise ValueError(f"发送失败：{res['failed'][0]['error'] if res['failed'] else '未知错误'}")
            self._send_json(200, {"ok": True, **res})
            return

        # ── 12. Extensions: TMDB / Portal / Broadcasts / Fun ──
        if method == "POST" and path == "/api/ext/commands/sync":
            if not bot.config.bot_token:
                raise ValueError("尚未配置 TELEGRAM_BOT_TOKEN")
            bot.sync_all_command_menus()
            self._send_json(200, {"ok": True})
            return

        if method == "GET" and path == "/api/broadcasts":
            self._send_json(200, {"ok": True, "broadcasts": bot.storage.list_scheduled_broadcasts()})
            return

        if method == "POST" and path == "/api/broadcasts":
            body = self._read_json_body()
            job = bot.storage.upsert_scheduled_broadcast(body)
            self._send_json(200, {"ok": True, "broadcast": job, "broadcasts": bot.storage.list_scheduled_broadcasts()})
            return

        m_bc_run = re.fullmatch(r"/api/broadcasts/(\d+)/run", path)
        if m_bc_run and method == "POST":
            bid = int(m_bc_run.group(1))
            job = bot.storage.get_scheduled_broadcast(bid)
            if not job:
                self._send_json(404, {"ok": False, "error": "定时播报任务不存在"})
                return
            if not bot.config.bot_token:
                raise ValueError("尚未配置 TELEGRAM_BOT_TOKEN，无法试发")
            res = bot.execute_broadcast_job(job, test_only=True)
            self._send_json(200, {"ok": bool(res.get("ok")), **res, "broadcasts": bot.storage.list_scheduled_broadcasts()})
            return

        m_bc = re.fullmatch(r"/api/broadcasts/(\d+)", path)
        if m_bc:
            bid = int(m_bc.group(1))
            if method == "PUT":
                body = self._read_json_body()
                body["id"] = bid
                job = bot.storage.upsert_scheduled_broadcast(body)
                self._send_json(200, {"ok": True, "broadcast": job, "broadcasts": bot.storage.list_scheduled_broadcasts()})
                return
            if method == "DELETE":
                ok = bot.storage.delete_scheduled_broadcast(bid)
                self._send_json(200, {"ok": ok, "broadcasts": bot.storage.list_scheduled_broadcasts()})
                return

        if method == "GET" and path == "/api/fun/summary":
            cid = int(qs.get("chat_id", ["0"])[0] or 0)
            groups = bot.storage.list_chat_settings()
            if cid == 0 and groups:
                for g in groups:
                    if int(g["chat_id"]) < 0:
                        cid = int(g["chat_id"])
                        break
            quotes = bot.storage.list_quotes(chat_id=0, limit=50)
            rank = bot.storage.get_bone_leaderboard(cid, limit=15) if cid else []
            self._send_json(200, {"ok": True, "chat_id": cid, "quotes": quotes, "leaderboard": rank, "groups": groups})
            return

        m_qt = re.fullmatch(r"/api/fun/quotes/(\d+)", path)
        if m_qt and method == "DELETE":
            ok = bot.storage.delete_quote(int(m_qt.group(1)))
            self._send_json(200, {"ok": ok, "quotes": bot.storage.list_quotes(chat_id=0, limit=50)})
            return

        if method == "POST" and path == "/api/fun/quotes/prune":
            body = self._read_json_body()
            cid = int(body.get("chat_id") or 0)
            dry_run = bool(body.get("dry_run", False))
            res = bot.social_memory.audit_and_prune_auto_quotes(cid, dry_run=dry_run)
            res["quotes"] = bot.storage.list_quotes(chat_id=0, limit=50)
            self._send_json(200, res)
            return

        # ── 13. V2 Extensions: Vision Probe / Ops / Raffles / Bone Shop ──
        if method == "POST" and path == "/api/ext/vision/probe":
            import struct, zlib
            body = self._read_json_body()
            apply_best = bool(body.get("apply", False))
            eff = bot.runtime.to_config()
            if not eff.llm_base_url or not eff.llm_api_key:
                raise ValueError("请先在「模型与联网」配置 LLM Base URL 与 API Key")
            # 拉取模型列表并用微型红图实测多模态视觉识别
            candidates: list[str] = []
            try:
                fetched, _ = fetch_available_models(eff.llm_base_url, eff.llm_api_key, proxy_url=eff.llm_proxy_url)
                candidates = [str(m) for m in fetched if m]
            except Exception:
                candidates = []
            if eff.llm_model and eff.llm_model not in candidates:
                candidates.insert(0, eff.llm_model)
            # 生成 32x32 纯红 PNG
            def _chunk(ct: bytes, d: bytes) -> bytes:
                return struct.pack(">I", len(d)) + ct + d + struct.pack(">I", zlib.crc32(ct + d) & 0xFFFFFFFF)
            raw_px = b"".join(b"\x00" + b"\xff\x00\x00" * 32 for _ in range(32))
            red_png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", 32, 32, 8, 2, 0, 0, 0)) + _chunk(b"IDAT", zlib.compress(raw_px)) + _chunk(b"IEND", b"")
            results = []
            best = ""
            for m in candidates[:8]:
                t0 = time.monotonic()
                try:
                    ans = bot.llm.chat_vision(
                        "你是视觉测试助手，只回答颜色名称。",
                        "这张图片是什么颜色？只答两个字。",
                        red_png,
                        mime_type="image/png",
                        model=m,
                        max_tokens=24,
                        temperature=0.1,
                        timeout_sec=20,
                    )
                    ms = int(round((time.monotonic() - t0) * 1000))
                    supported = "红" in ans or "red" in ans.lower()
                    results.append({"model": m, "ok": supported, "latency_ms": ms, "reply": ans[:40]})
                    if supported and not best:
                        best = m
                except Exception as exc:
                    ms = int(round((time.monotonic() - t0) * 1000))
                    results.append({"model": m, "ok": False, "latency_ms": ms, "error": str(exc)[:100]})
            if apply_best and best:
                bot.runtime.update({"vision_model": best})
                bot.reload_runtime()
            self._send_json(200, {"ok": bool(best), "recommended": best, "applied": bool(apply_best and best), "results": results})
            return

        if method == "GET" and path == "/api/ext/ops":
            rt = bot.runtime.get_all()
            services = bot.ops_monitor.check_all(rt)
            summary = bot._build_ops_summary()
            self._send_json(200, {"ok": True, "services": services, "summary": summary})
            return

        if method == "GET" and path == "/api/ext/raffles":
            status = qs.get("status", ["all"])[0]
            self._send_json(200, {"ok": True, "raffles": bot.storage.list_raffles(status=status, limit=50), "groups": bot.storage.list_chat_settings()})
            return

        if method == "POST" and path == "/api/ext/raffles":
            from .bot_extensions_v2 import _format_raffle_card_html, _raffle_markup
            body = self._read_json_body()
            cid = int(body.get("chat_id") or 0)
            if not cid:
                raise ValueError("请选择目标群组")
            if not bot.config.bot_token:
                raise ValueError("尚未配置 TELEGRAM_BOT_TOKEN，无法在群里发抽奖卡片")
            cs = bot.storage.get_chat_settings(cid)
            chat_title = str(body.get("chat_title") or cs.get("title") or cid)
            dur_min = max(1, min(14 * 1440, int(body.get("duration_minutes") or 30)))
            raffle = bot.storage.create_raffle(
                chat_id=cid,
                chat_title=chat_title,
                thread_id=None,
                prize=str(body.get("prize") or ""),
                winner_count=int(body.get("winner_count") or 1),
                entry_cost_bones=int(body.get("entry_cost_bones") or 0),
                require_checkin=bool(body.get("require_checkin", False)),
                creator_id=int(bot.config.owner_tg_ids[0]) if bot.config.owner_tg_ids else 0,
                creator_name="柴柴管理后台",
                duration_sec=dur_min * 60,
            )
            sent = bot.api.send_message(cid, _format_raffle_card_html(raffle), reply_markup=_raffle_markup(raffle))
            mid = int((sent or {}).get("message_id") or 0)
            if mid:
                bot.storage.set_raffle_message_id(int(raffle["id"]), mid)
                raffle["message_id"] = mid
            self._send_json(200, {"ok": True, "raffle": raffle, "raffles": bot.storage.list_raffles(limit=50)})
            return

        m_rf_act = re.fullmatch(r"/api/ext/raffles/(\d+)/(draw|cancel)", path)
        if m_rf_act and method == "POST":
            rid = int(m_rf_act.group(1))
            act = m_rf_act.group(2)
            if act == "draw":
                ok, reason, raffle = bot.storage.draw_raffle(rid)
            else:
                ok, reason, raffle = bot.storage.cancel_raffle(rid)
            if not ok or not raffle:
                raise ValueError(reason)
            if bot.config.bot_token:
                try:
                    bot._finalize_raffle_announcement(raffle)
                except Exception:
                    pass
            self._send_json(200, {"ok": True, "raffle": raffle, "raffles": bot.storage.list_raffles(limit=50)})
            return

        if method == "GET" and path == "/api/ext/shop/items":
            pool_stock = {"ready": False}
            raw_items = bot.storage.list_shop_items(enabled_only=False)
            enriched_items = bot._enrich_shop_items(raw_items)
            self._send_json(
                200,
                {
                    "ok": True,
                    "items": enriched_items,
                    "pool_stock": pool_stock,
                    "risk": bot.storage.get_bone_risk_overview(),
                    "orders": bot.storage.list_redemptions(limit=100),
                    "bones": bot.storage.list_all_user_bones(limit=120),
                    "ledger": bot.storage.list_bone_ledger(limit=60),
                    "groups": bot.storage.list_chat_settings(),
                },
            )
            return

        if method == "POST" and path == "/api/ext/weather/test":
            body = self._read_json_body()
            city = str(body.get("city") or "上海").strip() or "上海"
            rep = bot.weather.fetch_weather(city, force_refresh=True)
            self._send_json(
                200,
                {
                    "ok": True,
                    "city": rep.city,
                    "provider": rep.provider,
                    "condition": rep.condition,
                    "temp_c": rep.temp_c,
                    "feels_like_c": rep.feels_like_c,
                    "aqi": rep.aqi,
                    "rain_summary": rep.rain_summary,
                },
            )
            return

        if method == "POST" and path == "/api/ext/shop/items":
            body = self._read_json_body()
            item = bot.storage.upsert_shop_item(body)
            self._send_json(200, {"ok": True, "item": item, "items": bot._enrich_shop_items(bot.storage.list_shop_items(enabled_only=False))})
            return

        m_sh_item = re.fullmatch(r"/api/ext/shop/items/(\d+)", path)
        if m_sh_item:
            iid = int(m_sh_item.group(1))
            if method == "PUT":
                body = self._read_json_body()
                body["id"] = iid
                item = bot.storage.upsert_shop_item(body)
                self._send_json(200, {"ok": True, "item": item, "items": bot._enrich_shop_items(bot.storage.list_shop_items(enabled_only=False))})
                return
            if method == "DELETE":
                ok = bot.storage.delete_shop_item(iid)
                self._send_json(200, {"ok": ok, "items": bot._enrich_shop_items(bot.storage.list_shop_items(enabled_only=False))})
                return

        m_sh_codes = re.fullmatch(r"/api/ext/shop/items/(\d+)/codes", path)
        if m_sh_codes:
            iid = int(m_sh_codes.group(1))
            if method == "GET":
                codes = bot.storage.list_shop_codes(iid, limit=150)
                self._send_json(200, {"ok": True, "codes": codes})
                return
            if method == "POST":
                body = self._read_json_body()
                raw_codes = body.get("codes")
                if isinstance(raw_codes, str):
                    lines = [ln.strip() for ln in raw_codes.splitlines() if ln.strip()]
                elif isinstance(raw_codes, list):
                    lines = [str(x).strip() for x in raw_codes if str(x).strip()]
                else:
                    lines = []
                added = bot.storage.add_shop_codes(iid, lines)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "added": added,
                        "codes": bot.storage.list_shop_codes(iid, limit=150),
                        "items": bot.storage.list_shop_items(enabled_only=False),
                    },
                )
                return

        m_sh_code_del = re.fullmatch(r"/api/ext/shop/codes/(\d+)", path)
        if m_sh_code_del and method == "DELETE":
            ok = bot.storage.delete_shop_code(int(m_sh_code_del.group(1)))
            self._send_json(200, {"ok": ok})
            return

        m_sh_ord = re.fullmatch(r"/api/ext/shop/orders/(\d+)/(fulfill|cancel)", path)
        if m_sh_ord and method == "POST":
            oid = int(m_sh_ord.group(1))
            act = m_sh_ord.group(2)
            body = self._read_json_body()
            note = str(body.get("note") or "").strip()
            code = str(body.get("delivered_code") or "").strip()
            if act == "fulfill":
                ok, reason, order = bot.storage.fulfill_redemption(oid, note=note or "后台已确认发放", delivered_code=code)
                if not ok or not order:
                    raise ValueError(reason)
                if bot.config.bot_token and body.get("notify", True):
                    try:
                        import html as _html
                        msg = (
                            f"🎉 你兑换的 <b>{_html.escape(str(order['item_name']))}</b>（单号 <code>{_html.escape(str(order['order_no']))}</code>）已发放！"
                        )
                        if order.get("delivered_code"):
                            msg += f"\n🎁 兑换码：<code>{_html.escape(str(order['delivered_code']))}</code>"
                        if order.get("note"):
                            msg += f"\n📝 备注：{_html.escape(str(order['note']))}"
                        bot.api.send_message(int(order["user_id"]), msg)
                        bot.storage.mark_redemption_dm_delivered(int(order["id"]), True)
                    except Exception:
                        pass
            else:
                prev_ord = bot.storage.get_redemption(oid)
                pool_return_note = ""
                ok, reason, order = bot.storage.cancel_redemption(oid, note=(note or "后台驳回并退还骨头") + pool_return_note)
                if not ok or not order:
                    raise ValueError(reason)
                if bot.config.bot_token and body.get("notify", True):
                    try:
                        import html as _html
                        bot.api.send_message(
                            int(order["user_id"]),
                            f"你的兑换单 <code>{_html.escape(str(order['order_no']))}</code>（{_html.escape(str(order['item_name']))}）已取消，消耗的 <b>{int(order['cost_bones'])}</b> 根骨头已退回（当前余额 {int(order.get('balance_after', 0))} 根）。",
                        )
                    except Exception:
                        pass
            self._send_json(200, {"ok": True, "order": order, "orders": bot.storage.list_redemptions(limit=60), "items": bot._enrich_shop_items(bot.storage.list_shop_items(enabled_only=False))})
            return

        if method == "POST" and path == "/api/ext/shop/bones/adjust":
            body = self._read_json_body()
            cid = int(body.get("chat_id") or 0)
            uid = int(body.get("user_id") or 0)
            delta = int(body.get("delta") or 0)
            if not cid or not uid or delta == 0:
                raise ValueError("请填写群组、用户 ID 及非零骨头变更数")
            res = bot.storage.adjust_user_bones(
                chat_id=cid,
                user_id=uid,
                user_name=str(body.get("user_name") or f"用户{uid}"),
                username=str(body.get("username") or ""),
                delta=delta,
                reason=str(body.get("reason") or "后台手动调整"),
                ref_id="admin_manual",
            )
            self._send_json(200, {"ok": True, "result": res, "bones": bot.storage.list_all_user_bones(limit=60), "ledger": bot.storage.list_bone_ledger(limit=40)})
            return

        m_sh_ord_del = re.fullmatch(r"/api/ext/shop/orders/(\d+)", path)
        if m_sh_ord_del and method == "DELETE":
            ok, reason = bot.storage.delete_redemption(int(m_sh_ord_del.group(1)))
            if not ok:
                raise ValueError(reason)
            self._send_json(200, {"ok": True, "orders": bot.storage.list_redemptions(limit=100)})
            return

        m_sh_bone_del = re.fullmatch(r"/api/ext/shop/bones/(-?\d+)/(\d+)", path)
        if m_sh_bone_del and method == "DELETE":
            ok = bot.storage.delete_user_bones(int(m_sh_bone_del.group(1)), int(m_sh_bone_del.group(2)))
            self._send_json(
                200,
                {
                    "ok": ok,
                    "bones": bot.storage.list_all_user_bones(limit=120),
                    "ledger": bot.storage.list_bone_ledger(limit=60),
                },
            )
            return

        if method == "POST" and path == "/api/ext/shop/allowed-chats":
            body = self._read_json_body()
            act = str(body.get("action") or "add").strip().lower()
            raw_cid = str(body.get("chat_id") or "").strip()
            if not raw_cid or not raw_cid.lstrip("-").isdigit() or raw_cid == "-":
                raise ValueError("请输入有效的群组 Chat ID（例如 -1003519150471）")
            cid = int(raw_cid)
            if act == "add" and cid >= 0:
                raise ValueError("官方积分群白名单仅支持群组（负数 Chat ID），不可添加私聊用户")
            cur_ids = set(bot._parse_id_set(bot.runtime.get_all().get("bone_allowed_chat_ids")))
            if act == "remove":
                cur_ids.discard(cid)
            else:
                cur_ids.add(cid)
            new_csv = ",".join(str(x) for x in sorted(cur_ids))
            bot.runtime.update({"bone_allowed_chat_ids": new_csv})
            bot.reload_runtime()
            self._send_json(200, {"ok": True, "bone_allowed_chat_ids": new_csv})
            return

        if method == "POST" and path == "/api/ext/shop/bones/block":
            body = self._read_json_body()
            uid = int(body.get("user_id") or 0)
            block = bool(body.get("blocked", True))
            if uid <= 0:
                raise ValueError("无效的用户 ID")
            cur_raw = str(bot.runtime.get_all().get("bone_blocked_user_ids") or "")
            ids = {int(p.strip()) for p in cur_raw.replace("，", ",").split(",") if p.strip().isdigit()}
            if block:
                ids.add(uid)
            else:
                ids.discard(uid)
            new_csv = ",".join(str(x) for x in sorted(ids))
            bot.runtime.update({"bone_blocked_user_ids": new_csv})
            bot.reload_runtime()
            self._send_json(200, {"ok": True, "bone_blocked_user_ids": new_csv})
            return

        if method == "POST" and path == "/api/ext/shop/pin-panel":
            body = self._read_json_body()
            cid = int(body.get("chat_id") or 0)
            if cid == 0:
                allowed = sorted(bot._parse_id_set(bot.runtime.get_all().get("bone_allowed_chat_ids")))
                if allowed:
                    cid = int(allowed[0])
            if cid >= 0:
                raise ValueError("请选择需要置顶商店入口卡的目标群组")
            pin_flag = bool(body.get("pin", True))
            res = bot.publish_shop_panel(cid, pin=pin_flag)
            self._send_json(200, res)
            return

        # ── 13. Social Memory & Member Profiles (平时默默学习 & 群友性格说话画像) ──
        if method == "GET" and path.startswith("/api/social/avatar/"):
            raw_uid = path[len("/api/social/avatar/") :].strip("/")
            if not raw_uid.isdigit():
                self._send_json(400, {"ok": False, "error": "invalid user_id"})
                return
            uid = int(raw_uid)
            force_refresh = str(qs.get("refresh", ["0"])[0] or "0").strip().lower() in {"1", "true", "yes"}
            av = bot.get_user_avatar(uid, force=force_refresh)
            if not av:
                self._send_headers_common(
                    404,
                    "application/json; charset=utf-8",
                    2,
                    [("Cache-Control", "private, max-age=300")],
                )
                self.wfile.write(b"{}")
                return
            raw, ctype, _mtime = av
            etag = f'"{hashlib.md5(raw).hexdigest()[:16]}"'
            if not force_refresh and (self.headers.get("If-None-Match") or "").strip() == etag:
                self._send_headers_common(304, ctype, 0, [("ETag", etag), ("Cache-Control", "private, max-age=3600")])
                return
            self._send_headers_common(200, ctype, len(raw), [("ETag", etag), ("Cache-Control", "private, max-age=3600")])
            self.wfile.write(raw)
            return

        if method == "GET" and path == "/api/social/overview":
            raw_cid = str(qs.get("chat_id", [""])[0] or "").strip()
            cid = int(raw_cid) if (raw_cid and raw_cid.lstrip("-").isdigit() and raw_cid != "-") else None
            sort_mode = str(qs.get("sort", ["value"])[0] or "value").strip().lower()
            if sort_mode not in {"value", "chronological", "recent"}:
                sort_mode = "value"
            rt = bot.runtime.get_all()
            chats = bot.storage.list_chat_settings()
            profiles = bot.storage.list_member_profiles(chat_id=cid, limit=300)
            from .emotion_engine import get_bond_tier
            for p in profiles:
                p_uid = int(p.get("user_id") or 0)
                p_un = str(p.get("username") or "")
                p["is_owner"] = bool(bot.config.is_owner(p_uid, p_un))
                try:
                    bm = json.loads(str(p.get("behavior_metrics_json") or "{}"))
                    p["behavior_metrics"] = bm if isinstance(bm, dict) else {}
                except Exception:
                    p["behavior_metrics"] = {}
                try:
                    rel_sum = bot.storage.get_user_relationship_summary(p_uid) if p_uid else {}
                    aff = int(rel_sum.get("total_affinity") or 0)
                    p["bond"] = {
                        "affinity": aff,
                        "pet_name": str(rel_sum.get("pet_name") or ""),
                        "tier": get_bond_tier(aff),
                    }
                except Exception:
                    p["bond"] = {}
            # 👑 主人永远置顶，其余按累计真实发言深度降序
            profiles.sort(key=lambda x: (1 if x.get("is_owner") else 0, int(x.get("msg_count") or 0)), reverse=True)
            memories = bot.storage.list_group_memories(chat_id=cid, limit=1000, sort=sort_mode)
            distillations = bot.storage.list_group_distillations(chat_id=cid)
            coverage = bot.storage.get_chat_history_coverage(chat_id=cid)
            self._send_json(
                200,
                {
                    "ok": True,
                    "chats": chats,
                    "profiles": profiles,
                    "memories": memories,
                    "distillations": distillations,
                    "history_coverage": coverage,
                    "jobs": bot.social_memory.get_job_status(cid),
                    "totals": {
                        "profiles_total": bot.storage.count_member_profiles(chat_id=cid),
                        "memories_total": bot.storage.count_group_memories(chat_id=cid, enabled_only=False),
                        "memories_long_term": bot.storage.count_group_memories(chat_id=cid, enabled_only=True, long_term_only=True),
                    },
                    "settings": {
                        "social_learning_enabled": bool(rt.get("social_learning_enabled", True)),
                        "social_distill_enabled": bool(rt.get("social_distill_enabled", True)),
                        "social_learning_interval_min": int(rt.get("social_learning_interval_min", 25) or 25),
                        "social_learning_min_msgs": int(rt.get("social_learning_min_msgs", 20) or 20),
                        "social_realtime_trigger_msgs": int(rt.get("social_realtime_trigger_msgs", 22) or 22),
                        "social_memory_distill_threshold": int(rt.get("social_memory_distill_threshold", 16) or 16),
                        "social_memory_inject_enabled": bool(rt.get("social_memory_inject_enabled", True)),
                    },
                },
            )
            return

        if method == "POST" and path == "/api/social/distill":
            body = self._read_json_body()
            raw_cid = str(body.get("chat_id") or "").strip()
            if not raw_cid or not raw_cid.lstrip("-").isdigit() or raw_cid == "-":
                raise ValueError("请选择一个需要深度蒸馏的群组")
            cid = int(raw_cid)
            if cid >= 0:
                raise ValueError("完全蒸馏仅支持群组（负数 Chat ID）")
            rt = bot.runtime.get_all()
            full_hist = bool(body.get("full_history", False))
            hist_wins = max(2, min(14, int(body.get("history_windows") or 4)))
            if body.get("async_mode"):
                job = bot.social_memory.start_async_distill(
                    cid,
                    quote_learning_enabled=bool(rt.get("social_quote_learning_enabled", True)),
                    quote_daily_limit=int(rt.get("social_quote_daily_limit", 3) or 3),
                    full_history=full_hist,
                    history_windows=hist_wins,
                )
                self._send_json(200, {"ok": True, "async": True, "job": job})
                return
            res = bot.social_memory.full_distill_pipeline(
                cid,
                quote_learning_enabled=bool(rt.get("social_quote_learning_enabled", True)),
                quote_daily_limit=int(rt.get("social_quote_daily_limit", 3) or 3),
                full_history=full_hist,
                history_windows=hist_wins,
            )
            if not res.get("ok"):
                raise ValueError(str(res.get("error") or res.get("reason") or "蒸馏失败"))
            self._send_json(
                200,
                {
                    "ok": True,
                    "result": res,
                    "profiles": bot.storage.list_member_profiles(chat_id=cid, limit=300),
                    "memories": bot.storage.list_group_memories(chat_id=cid, limit=1000, sort="value"),
                    "distillations": bot.storage.list_group_distillations(chat_id=cid),
                    "history_coverage": bot.storage.get_chat_history_coverage(chat_id=cid),
                },
            )
            return

        if method == "POST" and path == "/api/social/learn":
            body = self._read_json_body()
            raw_cid = str(body.get("chat_id") or "").strip()
            if not raw_cid or not raw_cid.lstrip("-").isdigit() or raw_cid == "-":
                raise ValueError("请选择一个需要学习的群组")
            cid = int(raw_cid)
            if cid >= 0:
                raise ValueError("静默学习仅支持群组（负数 Chat ID）")
            force = bool(body.get("force", True))
            max_msgs = max(30, min(400, int(body.get("max_msgs") or 240)))
            res = bot.social_memory.learn_chat(cid, force=force, max_msgs=max_msgs)
            if not res.get("ok"):
                raise ValueError(str(res.get("error") or res.get("reason") or "学习失败"))
            self._send_json(
                200,
                {
                    "ok": True,
                    "result": res,
                    "profiles": bot.storage.list_member_profiles(chat_id=cid, limit=120),
                    "memories": bot.storage.list_group_memories(chat_id=cid, limit=120),
                },
            )
            return

        if method == "POST" and path == "/api/social/profiles/rebuild":
            body = self._read_json_body()
            raw_cid = str(body.get("chat_id") or "").strip()
            if not raw_cid or not raw_cid.lstrip("-").isdigit() or raw_cid == "-":
                raise ValueError("请选择一个需要深度重塑画像的群组")
            cid = int(raw_cid)
            if cid >= 0:
                raise ValueError("仅支持群组（负数 Chat ID）")
            max_u = max(3, min(35, int(body.get("max_users") or 20)))
            if body.get("async_mode", True):
                job = bot.social_memory.start_async_profile_rebuild(cid, max_users=max_u)
                self._send_json(200, {"ok": True, "async": True, "job": job})
                return
            res = bot.social_memory.rebuild_chat_profiles(cid, max_users=max_u)
            if not res.get("ok"):
                raise ValueError(str(res.get("error") or "深度重塑失败"))
            self._send_json(200, {"ok": True, "result": res})
            return

        m_sp_re = re.fullmatch(r"/api/social/profiles/(-?\d+)/(\d+)/reanalyze", path)
        if m_sp_re and method == "POST":
            cid, uid = int(m_sp_re.group(1)), int(m_sp_re.group(2))
            res = bot.social_memory.deep_analyze_member_profile(cid, uid)
            if not res.get("ok"):
                raise ValueError(str(res.get("error") or "单人深度重析失败"))
            self._send_json(200, {"ok": True, "profile": res["profile"], "metrics": res.get("metrics") or {}})
            return

        m_sp = re.fullmatch(r"/api/social/profiles/(-?\d+)/(\d+)", path)
        if m_sp and method == "PUT":
            cid, uid = int(m_sp.group(1)), int(m_sp.group(2))
            body = self._read_json_body()
            pf = bot.storage.upsert_member_profile(
                chat_id=cid,
                user_id=uid,
                user_name=str(body.get("user_name") or ""),
                aliases=str(body.get("aliases") or ""),
                impression_summary=str(body["impression_summary"]) if "impression_summary" in body else None,
                personality=str(body.get("personality") or ""),
                speaking_style=str(body.get("speaking_style") or ""),
                expertise=str(body["expertise"]) if "expertise" in body else None,
                catchphrases=str(body["catchphrases"]) if "catchphrases" in body else None,
                social_bonds=str(body["social_bonds"]) if "social_bonds" in body else None,
                interests=str(body.get("interests") or ""),
                relation_notes=str(body.get("relation_notes") or ""),
                memory_anchors=str(body["memory_anchors"]) if "memory_anchors" in body else None,
                correction_notes=str(body["correction_notes"]) if "correction_notes" in body else None,
                denied_aliases=str(body["denied_aliases"]) if "denied_aliases" in body else None,
                sample_quotes=str(body.get("sample_quotes") or ""),
            )
            pf["is_owner"] = bool(bot.config.is_owner(uid, str(pf.get("username") or "")))
            self._send_json(200, {"ok": True, "profile": pf})
            return

        if m_sp and method == "DELETE":
            cid, uid = int(m_sp.group(1)), int(m_sp.group(2))
            ok = bot.storage.delete_member_profile(cid, uid)
            self._send_json(200, {"ok": ok})
            return

        if method == "POST" and path == "/api/social/memories":
            body = self._read_json_body()
            raw_cid = str(body.get("chat_id") or "").strip()
            if not raw_cid or not raw_cid.lstrip("-").isdigit() or raw_cid == "-":
                raise ValueError("请选择所属群组")
            cid = int(raw_cid)
            topic = str(body.get("topic") or "").strip()
            content = str(body.get("content") or "").strip()
            if not topic or not content:
                raise ValueError("标题与记忆正文不能为空")
            chat_title = str(bot.storage.get_chat_settings(cid).get("title") or "")
            mem = bot.storage.upsert_group_memory(
                chat_id=cid,
                chat_title=chat_title,
                category=str(body.get("category") or "fact"),
                topic=topic,
                content=content,
                keywords=str(body.get("keywords") or ""),
                who=str(body.get("who") or ""),
                enabled=bool(body.get("enabled", True)),
            )
            self._send_json(200, {"ok": True, "memory": mem})
            return

        m_sm = re.fullmatch(r"/api/social/memories/(\d+)", path)
        if m_sm and method == "PUT":
            mid = int(m_sm.group(1))
            body = self._read_json_body()
            with bot.storage.connect() as c:
                ex_row = c.execute("SELECT * FROM group_memories WHERE id=?", (mid,)).fetchone()
            existing = dict(ex_row) if ex_row else None
            if not existing:
                raise ValueError("记忆条目不存在")
            mem = bot.storage.upsert_group_memory(
                chat_id=int(existing["chat_id"]),
                chat_title=str(existing.get("chat_title") or ""),
                category=str(body.get("category") if "category" in body else existing["category"]),
                topic=str(body.get("topic") if "topic" in body else existing["topic"]),
                content=str(body.get("content") if "content" in body else existing["content"]),
                keywords=str(body.get("keywords") if "keywords" in body else existing.get("keywords", "")),
                who=str(body.get("who") if "who" in body else existing.get("who", "")),
                memory_id=mid,
                enabled=bool(body["enabled"]) if "enabled" in body else bool(existing.get("enabled", 1)),
            )
            self._send_json(200, {"ok": True, "memory": mem})
            return

        if m_sm and method == "DELETE":
            ok = bot.storage.delete_group_memory(int(m_sm.group(1)))
            self._send_json(200, {"ok": ok})
            return

        # ── Member Watch & Cross-Group Dossier (跨全群群友监视与动态档案) ──
        if method == "GET" and path == "/api/watch/overview":
            rt_w = bot.runtime.get_all()
            watches = bot.storage.list_member_watches(enabled_only=False)
            events = bot.storage.list_watch_events(limit=80)
            for ev in events:
                cid_e = int(ev.get("chat_id") or 0)
                mid_e = int(ev.get("message_id") or 0)
                ev["tg_link"] = tg_message_link(cid_e, mid_e) if (cid_e < 0 and mid_e > 0) else ""
            groups_w = [g for g in bot.storage.list_chat_settings() if int(g.get("chat_id") or 0) < 0]
            known = bot.storage.search_known_members("", limit=50)
            self._send_json(
                200,
                {
                    "ok": True,
                    "enabled": bool(rt_w.get("member_watch_enabled", True)),
                    "watches": watches,
                    "events": events,
                    "groups": groups_w,
                    "known_members": known,
                },
            )
            return

        if method == "POST" and path == "/api/watch/settings":
            body = self._read_json_body()
            if "member_watch_enabled" in body:
                bot.runtime.update({"member_watch_enabled": bool(body["member_watch_enabled"])})
                bot.reload_runtime()
            self._send_json(200, {"ok": True, "enabled": bool(bot.runtime.get_all().get("member_watch_enabled", True))})
            return

        if method == "GET" and path == "/api/watch/members":
            q_str = (qs.get("q") or [""])[0].strip()
            lim = int((qs.get("limit") or ["40"])[0] or 40)
            self._send_json(200, {"ok": True, "members": bot.storage.search_known_members(q_str, limit=lim)})
            return

        if method == "POST" and path == "/api/watch/rules":
            body = self._read_json_body()
            saved = bot.storage.upsert_member_watch(body)
            self._send_json(
                200,
                {"ok": True, "watch": saved, "watches": bot.storage.list_member_watches(enabled_only=False)},
            )
            return

        m_wr = re.fullmatch(r"/api/watch/rules/(\d+)", path)
        if m_wr:
            wid = int(m_wr.group(1))
            if method == "PUT":
                body = self._read_json_body()
                existing = bot.storage.get_member_watch(wid)
                if not existing:
                    raise ValueError("监视规则不存在")
                merged = dict(existing)
                merged.update(body)
                merged["id"] = wid
                saved = bot.storage.upsert_member_watch(merged)
                self._send_json(
                    200,
                    {"ok": True, "watch": saved, "watches": bot.storage.list_member_watches(enabled_only=False)},
                )
                return
            if method == "DELETE":
                removed = bot.storage.delete_member_watch(wid)
                self._send_json(
                    200,
                    {
                        "ok": removed is not None,
                        "watches": bot.storage.list_member_watches(enabled_only=False),
                    },
                )
                return

        if method == "GET" and path == "/api/watch/events":
            wid_q = int((qs.get("watch_id") or ["0"])[0] or 0) or None
            uid_q = int((qs.get("user_id") or ["0"])[0] or 0) or None
            et_q = (qs.get("event_type") or [""])[0].strip()
            lim_q = int((qs.get("limit") or ["100"])[0] or 100)
            events = bot.storage.list_watch_events(watch_id=wid_q, target_user_id=uid_q, event_type=et_q, limit=lim_q)
            for ev in events:
                cid_e = int(ev.get("chat_id") or 0)
                mid_e = int(ev.get("message_id") or 0)
                ev["tg_link"] = tg_message_link(cid_e, mid_e) if (cid_e < 0 and mid_e > 0) else ""
            self._send_json(200, {"ok": True, "events": events})
            return

        if method == "DELETE" and path == "/api/watch/events":
            wid_q = int((qs.get("watch_id") or ["0"])[0] or 0) or None
            deleted = bot.storage.clear_watch_events(watch_id=wid_q)
            self._send_json(200, {"ok": True, "deleted": deleted})
            return

        if method == "GET" and path == "/api/watch/dossier":
            uid_q = int((qs.get("user_id") or ["0"])[0] or 0)
            uname_q = (qs.get("username") or [""])[0].strip()
            q_str = (qs.get("q") or [""])[0].strip()
            cid_q = int((qs.get("chat_id") or ["0"])[0] or 0) or None
            kw_q = (qs.get("keyword") or [""])[0].strip()
            lim_q = int((qs.get("limit") or ["40"])[0] or 40)
            dossier = bot.storage.get_member_dossier(
                user_id=uid_q,
                username=uname_q,
                query=q_str,
                chat_id=cid_q,
                keyword=kw_q,
                recent_limit=lim_q,
            )
            if not dossier:
                self._send_json(404, {"ok": False, "error": "未找到匹配的群友记录"})
                return
            for m in dossier.get("recent_messages") or []:
                mc = int(m.get("chat_id") or 0)
                mm = int(m.get("message_id") or 0)
                m["tg_link"] = tg_message_link(mc, mm) if (mc < 0 and mm > 0) else ""
            self._send_json(200, {"ok": True, "dossier": dossier})
            return

        if method == "GET" and path == "/api/permissions":
            from .permissions import PERMISSION_CATALOG
            grants = bot.storage.list_user_permissions(limit=200)
            groups_p = [g for g in bot.storage.list_chat_settings() if int(g.get("chat_id") or 0) < 0]
            known_p = bot.storage.search_known_members("", limit=60)
            self._send_json(
                200,
                {
                    "ok": True,
                    "catalog": PERMISSION_CATALOG,
                    "grants": grants,
                    "groups": groups_p,
                    "known_members": known_p,
                },
            )
            return

        if method == "POST" and path == "/api/permissions":
            from .permissions import PERMISSION_MAP
            body = self._read_json_body()
            grant_id = int(body.get("id") or 0)
            uid = int(body.get("user_id") or 0)
            un = str(body.get("username") or "").strip().lstrip("@").lower()
            nm = str(body.get("user_name") or "").strip()
            q_lookup = str(body.get("query") or "").strip()
            if uid <= 0 and (un or q_lookup):
                hit = bot.storage.resolve_member_target(un or q_lookup)
                if hit:
                    uid = int(hit.get("user_id") or 0)
                    un = un or str(hit.get("username") or "").strip().lstrip("@").lower()
                    nm = nm or str(hit.get("user_name") or "").strip()
            scid = int(body.get("scope_chat_id") or 0)
            stitle = str(body.get("scope_chat_title") or "").strip()
            if scid < 0 and not stitle:
                cs_p = bot.storage.get_chat_settings(scid)
                stitle = str(cs_p.get("title") or scid)
            raw_perms = body.get("perms") or []
            if isinstance(raw_perms, str):
                raw_perms = [x.strip() for x in re.split(r"[,，;\s]+", raw_perms) if x.strip()]
            clean_perms = [p for p in raw_perms if p in PERMISSION_MAP]
            mode = str(body.get("mode") or "replace").strip().lower()
            if mode not in {"add", "replace", "remove"}:
                mode = "replace"
            owner_uid = int(bot.config.owner_tg_ids[0]) if bot.config.owner_tg_ids else 0
            saved = bot.storage.upsert_user_permission(
                grant_id=grant_id,
                user_id=uid,
                username=un,
                user_name=nm,
                scope_chat_id=scid,
                scope_chat_title=stitle,
                perms=clean_perms,
                mode=mode,
                note=str(body.get("note") or ""),
                granted_by=owner_uid,
            )
            self._send_json(
                200,
                {
                    "ok": True,
                    "grant": saved,
                    "grants": bot.storage.list_user_permissions(limit=200),
                },
            )
            return

        if method == "GET" and path == "/api/soul/status":
            from .emotion_engine import get_bond_tier
            circ = bot.soul.circadian()
            moods = bot.soul.list_active_moods(limit=12)
            grp_titles = {int(g.get("chat_id") or 0): str(g.get("title") or "") for g in bot.storage.list_chat_settings()}
            for m in moods:
                cid_m = int(m.get("chat_id") or 0)
                m["chat_title"] = grp_titles.get(cid_m) or ("私聊" if cid_m > 0 else str(cid_m))
            top_rel = bot.storage.list_top_relationships(chat_id=None, limit=15)
            for r in top_rel:
                r["tier"] = get_bond_tier(int(r.get("affinity") or 0))
            stats = bot.storage.count_relationships()
            stk_stats = bot.storage.get_sticker_stats() if hasattr(bot.storage, "get_sticker_stats") else {}
            self._send_json(
                200,
                {
                    "ok": True,
                    "circadian": circ,
                    "moods": moods,
                    "top_bonds": top_rel,
                    "stats": stats,
                    "stickers": stk_stats,
                },
            )
            return

        if method == "POST" and path == "/api/soul/stickers/sync":
            body = self._read_json_body()
            raw_packs = str(body.get("packs") or bot.runtime.get_all().get("human_sticker_packs") or "").strip()
            pack_list = bot.stickers.parse_pack_names(raw_packs)
            results = []
            for pk in pack_list[:12]:
                results.append(bot.stickers.sync_sticker_pack(pk, source="admin_sync", max_items=50))
            self._send_json(200, {"ok": True, "results": results, "stickers": bot.storage.get_sticker_stats()})
            return

        if method == "POST" and path == "/api/soul/stickers/add":
            from .sticker_warmup import extract_sticker_pack_name
            body = self._read_json_body()
            pk = extract_sticker_pack_name(str(body.get("pack") or ""))
            if not pk:
                raise ValueError("请输入有效的 Telegram 贴纸包名或 https://t.me/addstickers/xxx 链接")
            res = bot.stickers.sync_sticker_pack(pk, source="admin_add", max_items=50)
            if not res.get("ok"):
                raise ValueError(str(res.get("error") or "同步贴纸包失败"))
            cur_packs = bot.stickers.parse_pack_names(str(bot.runtime.get_all().get("human_sticker_packs") or ""))
            if not any(p.lower() == res["name"].lower() for p in cur_packs):
                cur_packs.append(res["name"])
                bot.runtime.update({"human_sticker_packs": ",".join(cur_packs)})
                bot.reload_runtime()
            self._send_json(200, {"ok": True, "result": res, "packs_csv": ",".join(cur_packs), "stickers": bot.storage.get_sticker_stats()})
            return

        if method == "POST" and path == "/api/soul/stickers/delete":
            from .sticker_warmup import extract_sticker_pack_name
            body = self._read_json_body()
            pk = extract_sticker_pack_name(str(body.get("pack") or ""))
            if not pk:
                raise ValueError("缺少贴纸包名")
            removed = bot.storage.delete_stickers_by_set(pk)
            cur_packs = bot.stickers.parse_pack_names(str(bot.runtime.get_all().get("human_sticker_packs") or ""))
            kept = [p for p in cur_packs if p.lower() != pk.lower()]
            bot.runtime.update({"human_sticker_packs": ",".join(kept)})
            bot.reload_runtime()
            self._send_json(200, {"ok": True, "removed": removed, "packs_csv": ",".join(kept), "stickers": bot.storage.get_sticker_stats()})
            return

        if method == "POST" and path == "/api/soul/warmup":
            body = self._read_json_body()
            cid = int(body.get("chat_id") or 0)
            if cid >= 0:
                raise ValueError("请选择有效的群组 Chat ID（负数）")
            kind = "idle_icebreaker" if str(body.get("kind") or "") == "idle_icebreaker" else "daily_warmup"
            res = bot.warmup.trigger_group_warmup(cid, kind=kind, force=True)
            self._send_json(200, {"ok": True, **res})
            return

        m_pm = re.fullmatch(r"/api/permissions/(\d+)", path)
        if m_pm and method == "DELETE":
            gid = int(m_pm.group(1))
            ok = bot.storage.delete_user_permission(gid)
            self._send_json(
                200,
                {
                    "ok": ok,
                    "grants": bot.storage.list_user_permissions(limit=200),
                },
            )
            return

        self._send_json(404, {"ok": False, "error": f"接口不存在：{method} {path}"})
