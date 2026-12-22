"""Telegram Bot API 客户端（纯标准库，支持 HTTP CONNECT 代理与 multipart 音频/封面上传）。"""
from __future__ import annotations

import json
import logging
import secrets
import ssl
import urllib.error
import urllib.request

log = logging.getLogger("chaichai.tg")


class TelegramError(RuntimeError):
    def __init__(self, message: str, status_code: int = 0):
        super().__init__(message)
        self.status_code = status_code


class TelegramAPI:
    def __init__(self, bot_token: str, *, api_base: str = "https://api.telegram.org", proxy_url: str = ""):
        self.bot_token = bot_token.strip()
        self.api_base = api_base.rstrip("/")
        self.proxy_url = proxy_url.strip()
        self._ctx = ssl.create_default_context()

    def _opener(self, use_proxy: bool = True) -> urllib.request.OpenerDirector:
        handlers: list = [urllib.request.HTTPSHandler(context=self._ctx)]
        if use_proxy and self.proxy_url:
            handlers.insert(0, urllib.request.ProxyHandler({"http": self.proxy_url, "https": self.proxy_url}))
        else:
            handlers.insert(0, urllib.request.ProxyHandler({}))
        return urllib.request.build_opener(*handlers)

    def _url(self, method: str) -> str:
        return f"{self.api_base}/bot{self.bot_token}/{method}"

    def _request_raw(self, method: str, data: bytes, content_type: str, timeout: float) -> dict:
        req = urllib.request.Request(
            self._url(method),
            data=data,
            headers={"Content-Type": content_type, "Accept": "application/json"},
            method="POST",
        )
        try:
            with self._opener(use_proxy=bool(self.proxy_url)).open(req, timeout=timeout) as resp:
                raw = resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            err_body = exc.read(64 * 1024).decode("utf-8", errors="replace")
            try:
                parsed = json.loads(err_body)
                desc = str(parsed.get("description") or err_body[:160])
            except Exception:
                desc = err_body[:160]
            raise TelegramError(f"{method} HTTP {exc.code}: {desc}", exc.code) from None
        except Exception as exc:
            raise TelegramError(f"{method} net error: {type(exc).__name__}") from None

        parsed = json.loads(raw)
        if not parsed.get("ok"):
            raise TelegramError(f"{method} failed: {parsed.get('description', 'unknown')}", int(parsed.get("error_code") or 0))
        return parsed.get("result")

    def call(self, method: str, params: dict | None = None, *, timeout: float = 20.0):
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        body = json.dumps(clean, ensure_ascii=False).encode("utf-8")
        return self._request_raw(method, body, "application/json; charset=utf-8", timeout)

    def call_multipart(
        self,
        method: str,
        fields: dict[str, str],
        files: list[tuple[str, str, str, bytes]],
        *,
        timeout: float = 90.0,
    ):
        boundary = "----ChaiChaiBot" + secrets.token_hex(12)
        chunks: list[bytes] = []
        for k, v in fields.items():
            if v is None:
                continue
            chunks.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
            )
        for field_name, filename, content_type, payload in files:
            safe_fn = filename.replace('"', "_").replace("\r", "").replace("\n", "")
            header = (
                f'--{boundary}\r\n'
                f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_fn}"\r\n'
                f'Content-Type: {content_type}\r\n\r\n'
            ).encode("utf-8")
            chunks.append(header)
            chunks.append(payload)
            chunks.append(b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
        return self._request_raw(method, b"".join(chunks), f"multipart/form-data; boundary={boundary}", timeout)

    # ── Convenience Methods ──────────────────────────────────
    def get_me(self) -> dict:
        return self.call("getMe", timeout=12.0)

    def get_updates(self, offset: int, timeout_sec: int = 25) -> list[dict]:
        return self.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": timeout_sec,
                "allowed_updates": ["message", "callback_query", "my_chat_member", "chat_member"],
            },
            timeout=timeout_sec + 12.0,
        ) or []

    def send_chat_action(self, chat_id: int, action: str = "typing", thread_id: int | None = None) -> None:
        try:
            self.call("sendChatAction", {"chat_id": chat_id, "action": action, "message_thread_id": thread_id}, timeout=6.0)
        except Exception:
            pass

    def set_message_reaction(
        self,
        chat_id: int,
        message_id: int,
        emoji: str,
        *,
        is_big: bool = False,
    ) -> bool:
        """给指定消息静默点一个 Telegram 原生 Emoji Reaction（失败静默降级，绝不中断主流程）。"""
        em = str(emoji or "").strip()
        if not em or not message_id:
            return False
        try:
            self.call(
                "setMessageReaction",
                {
                    "chat_id": int(chat_id),
                    "message_id": int(message_id),
                    "reaction": [{"type": "emoji", "emoji": em}],
                    "is_big": bool(is_big),
                },
                timeout=6.0,
            )
            return True
        except Exception as exc:
            log.debug("setMessageReaction skipped (%s/%s %s): %s", chat_id, message_id, em, exc)
            return False

    def send_sticker(
        self,
        chat_id: int,
        sticker: str,
        *,
        reply_to_message_id: int | None = None,
        thread_id: int | None = None,
    ) -> dict:
        """发送一张 Telegram 贴纸（支持 file_id / URL）。"""
        params: dict = {
            "chat_id": int(chat_id),
            "sticker": str(sticker or "").strip(),
            "message_thread_id": thread_id,
        }
        if reply_to_message_id:
            params["reply_parameters"] = {"message_id": int(reply_to_message_id), "allow_sending_without_reply": True}
        return self.call("sendSticker", params, timeout=15.0)

    def get_sticker_set(self, name: str) -> dict:
        """获取指定公开贴纸包的贴纸清单（含每张贴纸的 file_id 与关联 Emoji）。"""
        return self.call("getStickerSet", {"name": str(name or "").strip()}, timeout=15.0)

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        parse_mode: str | None = "HTML",
        reply_to_message_id: int | None = None,
        thread_id: int | None = None,
        reply_markup: dict | None = None,
        disable_preview: bool = True,
    ) -> dict:
        if len(text) > 4000:
            text = text[:3980] + "\n…"
        params: dict = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "message_thread_id": thread_id,
            "reply_markup": reply_markup,
            "link_preview_options": {"is_disabled": disable_preview},
        }
        if reply_to_message_id:
            params["reply_parameters"] = {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
        try:
            return self.call("sendMessage", params, timeout=18.0)
        except TelegramError as exc:
            # Fallback to plain text if HTML entity parsing ever fails
            if parse_mode == "HTML" and exc.status_code == 400 and "parse entities" in str(exc).lower():
                params.pop("parse_mode", None)
                return self.call("sendMessage", params, timeout=18.0)
            raise

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        parse_mode: str | None = "HTML",
        reply_markup: dict | None = None,
        disable_preview: bool = True,
    ) -> dict | bool:
        params: dict = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text[:4000],
            "parse_mode": parse_mode,
            "link_preview_options": {"is_disabled": disable_preview},
        }
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        return self.call("editMessageText", params, timeout=15.0)

    def edit_message_reply_markup(
        self,
        chat_id: int | str,
        message_id: int,
        *,
        reply_markup: dict | None = None,
    ) -> bool:
        try:
            self.call(
                "editMessageReplyMarkup",
                {
                    "chat_id": chat_id,
                    "message_id": int(message_id),
                    "reply_markup": reply_markup if reply_markup is not None else {"inline_keyboard": []},
                },
                timeout=8.0,
            )
            return True
        except Exception:
            return False

    def delete_message(self, chat_id: int, message_id: int) -> bool:
        try:
            self.call("deleteMessage", {"chat_id": chat_id, "message_id": message_id}, timeout=8.0)
            return True
        except Exception:
            return False

    def answer_callback_query(self, callback_query_id: str, text: str = "", *, show_alert: bool = False) -> None:
        try:
            self.call(
                "answerCallbackQuery",
                {"callback_query_id": callback_query_id, "text": text[:190], "show_alert": show_alert},
                timeout=8.0,
            )
        except Exception:
            pass

    def send_audio(
        self,
        chat_id: int,
        audio_bytes: bytes,
        filename: str,
        mime_type: str,
        *,
        title: str,
        performer: str,
        duration: int = 0,
        caption: str = "",
        thumb_bytes: bytes | None = None,
        reply_to_message_id: int | None = None,
        thread_id: int | None = None,
        reply_markup: dict | None = None,
    ) -> dict:
        fields: dict[str, str] = {
            "chat_id": str(chat_id),
            "title": title[:120],
            "performer": performer[:120],
            "parse_mode": "HTML",
        }
        if duration > 0:
            fields["duration"] = str(int(duration))
        if caption:
            fields["caption"] = caption[:1000]
        if thread_id is not None:
            fields["message_thread_id"] = str(thread_id)
        if reply_to_message_id:
            fields["reply_parameters"] = json.dumps(
                {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
            )
        if reply_markup:
            fields["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        files = [("audio", filename, mime_type or "audio/mpeg", audio_bytes)]
        if thumb_bytes:
            fields["thumbnail"] = "attach://thumb"
            files.append(("thumb", "cover.jpg", "image/jpeg", thumb_bytes))
        return self.call_multipart("sendAudio", fields, files, timeout=110.0)

    def edit_message_photo(
        self,
        chat_id: int,
        message_id: int,
        photo_bytes: bytes,
        *,
        filename: str = "cover.jpg",
        mime_type: str = "image/jpeg",
        caption: str = "",
        reply_markup: dict | None = None,
    ) -> dict:
        """将已有消息原地替换为带说明的高清图片卡片（Telegram Bot API editMessageMedia）。"""
        media: dict = {
            "type": "photo",
            "media": "attach://cover",
            "parse_mode": "HTML",
        }
        if caption:
            media["caption"] = caption[:1000]
        fields: dict[str, str] = {
            "chat_id": str(chat_id),
            "message_id": str(message_id),
            "media": json.dumps(media, ensure_ascii=False),
        }
        if reply_markup is not None:
            fields["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        return self.call_multipart("editMessageMedia", fields, [("cover", filename, mime_type, photo_bytes)], timeout=35.0)

    def send_photo(
        self,
        chat_id: int,
        photo_bytes: bytes,
        *,
        filename: str = "cover.jpg",
        mime_type: str = "image/jpeg",
        caption: str = "",
        reply_to_message_id: int | None = None,
        thread_id: int | None = None,
        reply_markup: dict | None = None,
    ) -> dict:
        fields: dict[str, str] = {"chat_id": str(chat_id), "parse_mode": "HTML"}
        if caption:
            fields["caption"] = caption[:1000]
        if thread_id is not None:
            fields["message_thread_id"] = str(thread_id)
        if reply_to_message_id:
            fields["reply_parameters"] = json.dumps(
                {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
            )
        if reply_markup:
            fields["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        return self.call_multipart("sendPhoto", fields, [("photo", filename, mime_type, photo_bytes)], timeout=45.0)

    def get_file(self, file_id: str) -> dict:
        return self.call("getFile", {"file_id": str(file_id or "").strip()}, timeout=15.0) or {}

    def get_user_profile_photos(self, user_id: int, *, offset: int = 0, limit: int = 1) -> dict:
        """获取指定 Telegram 用户的个人头像列表（按最新优先，用于群友印象卡片头像展示）。"""
        uid = int(user_id or 0)
        if uid <= 0:
            return {}
        return (
            self.call(
                "getUserProfilePhotos",
                {"user_id": uid, "offset": max(0, int(offset)), "limit": max(1, min(10, int(limit)))},
                timeout=10.0,
            )
            or {}
        )

    def fetch_user_avatar_bytes(self, user_id: int, *, max_bytes: int = 1024 * 1024) -> tuple[bytes, str] | None:
        """自动拉取群友最新头像的适中清晰度字节流；若用户无头像或设置隐私隐藏则返回 None。"""
        uid = int(user_id or 0)
        if uid <= 0 or not self.bot_token:
            return None
        try:
            res = self.get_user_profile_photos(uid, limit=1)
        except Exception as exc:
            log.debug("getUserProfilePhotos skipped (uid=%s): %s", uid, exc)
            return None
        photos = res.get("photos") if isinstance(res, dict) else None
        if not isinstance(photos, list) or not photos or not isinstance(photos[0], list) or not photos[0]:
            return None
        sizes = [s for s in photos[0] if isinstance(s, dict) and s.get("file_id")]
        if not sizes:
            return None
        # Telegram 返回按分辨率从小到大排序（常见 160 / 320 / 640）：优先选 160~360px，兼顾清晰度与拉取速度
        chosen = None
        for item in sizes:
            w = int(item.get("width") or 0)
            if 160 <= w <= 360:
                chosen = item
                break
        if chosen is None:
            chosen = sizes[min(1, len(sizes) - 1)]
        file_id = str(chosen.get("file_id") or "").strip()
        if not file_id:
            return None
        try:
            finfo = self.get_file(file_id)
            fpath = str((finfo or {}).get("file_path") or "").strip()
            if not fpath:
                return None
            raw, ctype = self.download_file(fpath, max_bytes=max_bytes, timeout=12.0)
            if not raw:
                return None
            return raw, ctype
        except Exception as exc:
            log.debug("fetch_user_avatar_bytes download failed (uid=%s): %s", uid, exc)
            return None

    def download_file(self, file_path: str, *, max_bytes: int = 4 * 1024 * 1024, timeout: float = 25.0) -> tuple[bytes, str]:
        clean = str(file_path or "").strip().lstrip("/")
        if not clean or ".." in clean:
            raise TelegramError("invalid file_path")
        url = f"{self.api_base}/file/bot{self.bot_token}/{clean}"
        req = urllib.request.Request(url, headers={"User-Agent": "ChaiChaiBot/1.0"}, method="GET")
        try:
            with self._opener(use_proxy=bool(self.proxy_url)).open(req, timeout=timeout) as resp:
                ctype = str(resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                raw = resp.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            raise TelegramError(f"download_file HTTP {exc.code}", exc.code) from None
        except Exception as exc:
            raise TelegramError(f"download_file net error: {type(exc).__name__}") from None
        if len(raw) > max_bytes:
            raise TelegramError(f"文件体积超过上限（{max_bytes // (1024 * 1024)} MB）")
        if not ctype or ctype == "application/octet-stream":
            low = clean.lower()
            if low.endswith(".png"):
                ctype = "image/png"
            elif low.endswith(".webp"):
                ctype = "image/webp"
            else:
                ctype = "image/jpeg"
        return raw, ctype

    def send_document(
        self,
        chat_id: int,
        file_bytes: bytes,
        *,
        filename: str = "subtitle.srt",
        mime_type: str = "application/octet-stream",
        caption: str = "",
        reply_to_message_id: int | None = None,
        thread_id: int | None = None,
        reply_markup: dict | None = None,
    ) -> dict:
        safe_name = (filename or "file.bin").replace("/", "_").replace("\\", "_").strip() or "file.bin"
        fields: dict[str, str] = {"chat_id": str(chat_id), "parse_mode": "HTML"}
        if caption:
            fields["caption"] = caption[:1000]
        if thread_id is not None:
            fields["message_thread_id"] = str(thread_id)
        if reply_to_message_id:
            fields["reply_parameters"] = json.dumps(
                {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
            )
        if reply_markup:
            fields["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        return self.call_multipart(
            "sendDocument",
            fields,
            [("document", safe_name, mime_type or "application/octet-stream", file_bytes)],
            timeout=60.0,
        )

    def send_poll(
        self,
        chat_id: int,
        question: str,
        options: list[str],
        *,
        is_anonymous: bool = False,
        allows_multiple_answers: bool = False,
        reply_to_message_id: int | None = None,
        thread_id: int | None = None,
    ) -> dict:
        clean_opts = [{"text": str(o).strip()[:100]} for o in options if str(o).strip()][:10]
        if len(clean_opts) < 2:
            raise TelegramError("投票至少需要 2 个选项")
        payload: dict[str, object] = {
            "chat_id": chat_id,
            "question": str(question or "").strip()[:300],
            "options": clean_opts,
            "is_anonymous": bool(is_anonymous),
            "allows_multiple_answers": bool(allows_multiple_answers),
        }
        if thread_id is not None:
            payload["message_thread_id"] = thread_id
        if reply_to_message_id:
            payload["reply_parameters"] = {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
        return self.call("sendPoll", payload, timeout=15.0) or {}

    def get_chat_member(self, chat_id: int, user_id: int) -> dict:
        try:
            return self.call("getChatMember", {"chat_id": chat_id, "user_id": int(user_id)}, timeout=8.0) or {}
        except Exception:
            return {}

    def pin_chat_message(self, chat_id: int, message_id: int, *, disable_notification: bool = True) -> bool:
        try:
            self.call(
                "pinChatMessage",
                {"chat_id": chat_id, "message_id": int(message_id), "disable_notification": bool(disable_notification)},
                timeout=10.0,
            )
            return True
        except Exception:
            return False

    def set_my_commands(
        self,
        *,
        scope: dict | None = None,
        include_draw: bool = False,
        include_vision: bool = True,
        include_fun: bool = True,
        include_shop: bool = True,
        include_raffle: bool = True,
        **_unused: Any,
    ) -> None:
        commands = [
            {"command": "ccask", "description": "聊天提问（智能解答 / 联网 / 读网页链接）"},
            {"command": "ccteach", "description": "一句话现场教柴柴新本事 / AI 技能"},
            {"command": "ccskills", "description": "查看柴柴学会的本事列表"},
            {"command": "ccvibe", "description": "调节本群真人群友搭腔活跃度"},
            {"command": "ccweather", "description": "查实时天气、逐小时降雨与 7 天预报"},
        ]
        if include_vision:
            commands.append({"command": "ccdiag", "description": "AI 看图识图 / 截图排障"})
        if include_fun:
            commands.extend(
                [
                    {"command": "ccsign", "description": "每日幸运签到领骨头"},
                    {"command": "ccsoup", "description": "海龟汤推理游戏（内置十万汤库）"},
                    {"command": "ccstory", "description": "悬疑怪谈与微恐小故事"},
                    {"command": "ccquote", "description": "回复群友神发言收录进金句墙"},
                    {"command": "ccrank", "description": "骨头积分排行榜"},
                ]
            )
        if include_shop:
            commands.extend(
                [
                    {"command": "ccshop", "description": "骨头小卖部（积分兑换奖品）"},
                    {"command": "ccmyorders", "description": "查看我的骨头兑换记录"},
                ]
            )
        if include_raffle:
            commands.extend(
                [
                    {"command": "ccraffle", "description": "发起群抽奖（管理员/主人）"},
                    {"command": "ccpoll", "description": "一键发起群投票"},
                ]
            )
        commands.extend(
            [
                {"command": "ccbond", "description": "查看与柴柴的亲密度羁绊与牵挂"},
                {"command": "ccmood", "description": "看看柴柴此刻生物钟与心情状态"},
                {"command": "ccsticker", "description": "查看/收藏/导入情绪贴纸库"},
                {"command": "ccrecap", "description": "一键爬楼梳理群聊话题脉络"},
                {"command": "ccdistill", "description": "跨全历史深度蒸馏提纯本群记忆与画像"},
                {"command": "ccstudy", "description": "查看本群记忆与学习汇报"},
                {"command": "ccme", "description": "查看或纠正柴柴对我的印象画像"},
                {"command": "ccstats", "description": "查看今日群聊龙王榜与数据刊"},
            ]
        )
        if include_draw:
            commands.append({"command": "ccdraw", "description": "AI 创意生图"})
        commands.append({"command": "cchelp", "description": "查看完整互动手册"})
        payload: dict = {"commands": commands[:100]}
        if scope:
            payload["scope"] = scope
        self.call("setMyCommands", payload, timeout=12.0)

    def delete_my_commands(self, *, scope: dict) -> None:
        self.call("deleteMyCommands", {"scope": scope}, timeout=12.0)
