"""AI 生图客户端：支持 OpenAI /images/edits（参考图一致性）、/images/generations 与多模态 /chat/completions。"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
import secrets
import ssl
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("chaichai.image")

DEFAULT_MASCOT_REF_PATH = Path(__file__).resolve().parent / "assets" / "chaichai_mascot_ref.jpg"

DEFAULT_MASCOT_PROFILE = (
    "Keep the exact chibi Shiba Inu mascot character design from the reference image: "
    "extra-thick bold rounded black sticker outlines, warm peachy-orange fur (#F3A252), "
    "pure white rounded cheeks/muzzle and white rounded triangle inner ears, two round white dot eyebrows, "
    "playful glossy black dot eyes (or cheerful winking smile), tiny rounded black nose, "
    "happy open smiling mouth with a coral-pink tongue, big rosy coral-pink oval blush spots on both cheeks, "
    "clean crisp 2D flat-vector kawaii mascot illustration with bold pop colors (lively sky blue #29B6F6 accent, "
    "white comic motion dashes, and bold yellow four-point star sparkles), no realistic fur texture, no watermark."
)

_MASCOT_TRIGGER_RE = re.compile(r"(柴柴|柴犬|小柴|shiba|doge|吉祥物|群宠|mascot|头像)", re.I)

DRAW_CMD_RE = re.compile(
    r"^(?:/cc(?:draw|img|image|paint)(?:@[a-zA-Z0-9_]+)?\s+|(?:画一张|画个|画幅|画一只|画一个|生图|帮我画)(?:[!！])?[\s:：]*)(.+)$",
    re.I | re.S,
)

STYLE_PRESETS: dict[str, tuple[str, str]] = {
    "auto": ("自动（跟随描述）", ""),
    "shiba_flat": (
        "柴柴粗边插画",
        "bold thick rounded black outline 2D flat-vector chibi mascot illustration, lively sky-blue (#29B6F6) and warm peachy-orange pop palette, crisp cel fills, comic yellow four-point star sparkles and white motion dashes, no realistic fur, no watermark",
    ),
    "anime": ("日系精致插画", "high quality anime illustration, clean lineart, vibrant atmospheric lighting, detailed eyes, no text, no watermark"),
    "cinema": ("电影胶片写实", "cinematic 35mm film still, dramatic natural lighting, shallow depth of field, rich color grading, ultra detailed, no text"),
    "minimal": ("极简高级设计", "minimalist geometric design, smooth gradients, generous negative space, refined aesthetic, studio lighting, no text"),
    "sticker": (
        "柴柴贴纸风",
        "cute kawaii die-cut sticker illustration, extra-thick bold rounded black outer contour, glossy flat vector colors, rosy oval blush, playful comic sparkles and speech bubble accents, centered composition, no watermark",
    ),
}

_DATA_URI_RE = re.compile(r"data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)", re.I)
_MD_IMG_URL_RE = re.compile(r"!\[[^\]]*\]\((https?://[^)\s]+)\)")
_RAW_IMG_URL_RE = re.compile(r"https?://[^\s<>\"'）)]+\.(?:png|jpg|jpeg|webp)(?:\?[^\s<>\"'）)]*)?", re.I)

DEFAULT_IMAGE_REFINE_PROMPT = (
    "你是 AI 绘画提示词润色师。将用户的中文/简短画面描述扩写为 1 段清晰、有构图/光影/材质细节的英文生图提示词"
    "（如果用户明确要求画中文文字，则保留对应文字说明）。不要解释，不要加引号或前缀，直接输出最终提示词，控制在 120 词以内。"
)


class ImageGenError(RuntimeError):
    pass


@dataclass
class GeneratedImage:
    image_bytes: bytes
    mime_type: str
    filename: str
    original_prompt: str
    final_prompt: str
    model: str
    size: str
    style: str = "auto"
    used_ref: bool = False


def parse_draw_input(raw: str, default_style: str = "auto") -> tuple[str, str]:
    """解析 `[风格] 画面描述` 或 `--style xxx` 语法，返回 (style_key, prompt)。"""
    text = " ".join(str(raw or "").split()).strip()
    style = default_style if default_style in STYLE_PRESETS else "auto"
    m = re.match(r"^\[([a-zA-Z0-9_\u4e00-\u9fff-]+)\]\s*(.+)$", text)
    if m:
        tag = m.group(1).lower()
        rest = m.group(2).strip()
        alias = {
            "扁平": "shiba_flat", "插画": "shiba_flat", "柴柴": "shiba_flat", "flat": "shiba_flat",
            "二次元": "anime", "动漫": "anime", "日系": "anime", "anime": "anime",
            "电影": "cinema", "写实": "cinema", "摄影": "cinema", "cinema": "cinema",
            "极简": "minimal", "minimal": "minimal",
            "贴纸": "sticker", "表情包": "sticker", "sticker": "sticker",
            "自动": "auto", "auto": "auto",
        }
        if tag in STYLE_PRESETS:
            return tag, rest
        if tag in alias:
            return alias[tag], rest
    return style, text


def _opener(proxy_url: str, target_url: str) -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()
    handlers: list = [urllib.request.HTTPSHandler(context=ctx)]
    low = target_url.lower()
    if proxy_url and not any(h in low for h in ("127.0.0.1", "localhost", "::1")):
        handlers.insert(0, urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    else:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _guess_mime(data: bytes, fallback: str = "image/png") -> tuple[str, str]:
    if data.startswith(b"\x89PNG"):
        return "image/png", "chaichai_art.png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "chaichai_art.jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp", "chaichai_art.webp"
    ext = "jpg" if "jpeg" in fallback else ("webp" if "webp" in fallback else "png")
    return fallback, f"chaichai_art.{ext}"


def _download_image(url: str, proxy_url: str, max_bytes: int = 12 * 1024 * 1024) -> tuple[bytes, str]:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ImageGenError("生图返回了无效的图片地址")
    req = urllib.request.Request(url, headers={"User-Agent": "ChaiChaiBot/1.0"})
    with _opener(proxy_url, url).open(req, timeout=35) as resp:
        raw = resp.read(max_bytes + 1)
        if not raw or len(raw) > max_bytes:
            raise ImageGenError("生成的图片为空或超过 12 MB 上限")
        ctype = (resp.headers.get("Content-Type") or "image/png").split(";", 1)[0].strip().lower()
        return raw, ctype


class ImageGenerator:
    """支持运行时热配置 dict 与官方柴柴参考图一致性的生图客户端。"""

    def __init__(self, settings_getter, llm_refiner=None, mascot_ref_getter=None):
        self._get_settings = settings_getter
        self._llm_refiner = llm_refiner
        self._get_mascot_ref = mascot_ref_getter

    def _load_mascot_ref(self) -> tuple[bytes, str, str] | None:
        if self._get_mascot_ref is not None:
            try:
                got = self._get_mascot_ref()
                if got and got[0]:
                    return got[0], got[1], got[2]
            except Exception as exc:
                log.debug("mascot_ref_getter failed: %s", type(exc).__name__)
        if DEFAULT_MASCOT_REF_PATH.is_file():
            raw = DEFAULT_MASCOT_REF_PATH.read_bytes()
            mime, fn = _guess_mime(raw, "image/jpeg")
            return raw, mime, fn
        return None

    def cfg(self) -> dict:
        return self._get_settings()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg().get("image_enabled"))

    @property
    def configured(self) -> bool:
        """接口参数是否已填齐（不要求开放群内 /draw 总开关，供日报配图与后台试画复用）。"""
        c = self.cfg()
        return bool(
            str(c.get("image_base_url") or c.get("llm_base_url") or "").strip()
            and str(c.get("image_api_key") or c.get("llm_api_key") or "").strip()
            and str(c.get("image_model") or "").strip()
        )

    @property
    def ready(self) -> bool:
        return bool(self.enabled and self.configured)

    def check_blocked(self, prompt: str) -> str | None:
        raw_words = str(self.cfg().get("image_blocked_words") or "")
        low = str(prompt or "").lower()
        for w in re.split(r"[,，;\n]+", raw_words):
            kw = w.strip().lower()
            if kw and kw in low:
                return kw
        return None

    def generate(
        self,
        prompt: str,
        *,
        style: str | None = None,
        size: str | None = None,
        quality: str | None = None,
        refine_override: bool | None = None,
        refine_system_prompt: str = "",
        is_mascot_scene: bool = False,
        use_mascot_ref_override: bool | None = None,
    ) -> GeneratedImage:
        c = self.cfg()
        base = str(c.get("image_base_url") or c.get("llm_base_url") or "").strip().rstrip("/")
        api_key = str(c.get("image_api_key") or c.get("llm_api_key") or "").strip()
        model = str(c.get("image_model") or "").strip()
        if not (base and api_key and model):
            raise ImageGenError("生图接口尚未配置完成（请先在管理后台填写 Base URL / API Key / 模型）")

        clean_prompt = " ".join(str(prompt or "").split())[:600]
        if not clean_prompt:
            raise ImageGenError("请提供画面描述")

        blocked = self.check_blocked(clean_prompt)
        if blocked:
            raise ImageGenError("描述包含已限制的敏感词，换个健康可爱的主题吧～")

        default_style = str(c.get("image_default_style") or "auto")
        parsed_style, core_prompt = parse_draw_input(clean_prompt, default_style=default_style)
        eff_style = style if (style and style in STYLE_PRESETS) else parsed_style
        eff_size = str(size or c.get("image_size") or "1024x1024").strip()
        eff_quality = str(quality or c.get("image_quality") or "standard").strip()
        protocol = str(c.get("image_protocol") or "openai_images").strip().lower()
        proxy_url = str(c.get("image_proxy_url") or c.get("llm_proxy_url") or c.get("tg_proxy_url") or "").strip()
        timeout = max(15, min(180, int(c.get("image_timeout_sec") or 90)))
        negative = str(c.get("image_negative_prompt") or "").strip()

        ref_enabled = bool(c.get("image_use_mascot_ref", True)) if use_mascot_ref_override is None else bool(use_mascot_ref_override)
        mascot_match = bool(is_mascot_scene or eff_style == "shiba_flat" or _MASCOT_TRIGGER_RE.search(clean_prompt))
        want_mascot_ref = bool(ref_enabled and mascot_match)
        mascot_profile = str(c.get("image_mascot_profile") or DEFAULT_MASCOT_PROFILE).strip() if want_mascot_ref else ""
        ref_tuple = self._load_mascot_ref() if want_mascot_ref else None

        final_prompt = core_prompt
        use_refine = bool(c.get("image_refine_prompt")) if refine_override is None else bool(refine_override)
        if use_refine and self._llm_refiner is not None:
            try:
                refined = self._llm_refiner(core_prompt, refine_system_prompt or DEFAULT_IMAGE_REFINE_PROMPT)
                if refined and len(refined.strip()) >= 8:
                    final_prompt = refined.strip()[:900]
            except Exception as exc:
                log.debug("image prompt refine skipped: %s", type(exc).__name__)

        style_suffix = STYLE_PRESETS.get(eff_style, ("", ""))[1]
        if mascot_profile:
            final_prompt = f"{final_prompt}. Character reference requirement: {mascot_profile}"
        if style_suffix:
            final_prompt = f"{final_prompt}, {style_suffix}"
        if negative and protocol == "chat_image":
            final_prompt = f"{final_prompt}. Avoid: {negative}"

        used_ref = False
        if protocol == "chat_image":
            img_bytes, raw_mime = self._call_chat_image(base, api_key, model, final_prompt, proxy_url, timeout, ref_image=ref_tuple)
            used_ref = ref_tuple is not None
        elif ref_tuple is not None:
            try:
                img_bytes, raw_mime = self._call_openai_image_edits(
                    base, api_key, model, final_prompt, ref_tuple, eff_size, eff_quality, proxy_url, timeout
                )
                used_ref = True
            except ImageGenError as exc:
                log.warning("images/edits with mascot ref failed, fallback to generations with profile: %s", exc)
                img_bytes, raw_mime = self._call_openai_images(
                    base, api_key, model, final_prompt, eff_size, eff_quality, negative, proxy_url, timeout
                )
        else:
            img_bytes, raw_mime = self._call_openai_images(
                base, api_key, model, final_prompt, eff_size, eff_quality, negative, proxy_url, timeout
            )

        mime, filename = _guess_mime(img_bytes, raw_mime)
        return GeneratedImage(
            image_bytes=img_bytes,
            mime_type=mime,
            filename=filename,
            original_prompt=clean_prompt,
            final_prompt=final_prompt,
            model=model,
            size=eff_size,
            style=eff_style,
            used_ref=used_ref,
        )

    @staticmethod
    def _build_multipart(fields: list[tuple[str, str]], files: list[tuple[str, str, str, bytes]]) -> tuple[bytes, str]:
        boundary = f"----ChaiChaiImg{secrets.token_hex(12)}"
        parts: list[bytes] = []
        for name, val in fields:
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{val}\r\n".encode("utf-8")
            )
        for name, filename, ctype, raw in files:
            safe_fn = re.sub(r'["\r\n\\]+', "_", filename or "mascot_ref.jpg")
            header = (
                f"--{boundary}\r\n"
                f"Content-Disposition: form-data; name=\"{name}\"; filename=\"{safe_fn}\"\r\n"
                f"Content-Type: {ctype}\r\n\r\n"
            ).encode("utf-8")
            parts.append(header + raw + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        return b"".join(parts), f"multipart/form-data; boundary={boundary}"

    @staticmethod
    def _extract_openai_image_data(data: dict, proxy_url: str) -> tuple[bytes, str]:
        items = data.get("data") or data.get("images") or []
        if not isinstance(items, list) or not items:
            raise ImageGenError("生图接口未返回图片数据")
        first = items[0] if isinstance(items[0], dict) else {}
        b64 = first.get("b64_json") or first.get("base64")
        if isinstance(b64, str) and b64.strip():
            return base64.b64decode(b64.strip()), "image/png"
        url = str(first.get("url") or "").strip()
        if url:
            return _download_image(url, proxy_url)
        raise ImageGenError("生图响应缺少 url / b64_json 字段")

    def _call_openai_image_edits(
        self,
        base: str,
        api_key: str,
        model: str,
        prompt: str,
        ref_image: tuple[bytes, str, str],
        size: str,
        quality: str,
        proxy_url: str,
        timeout: int,
    ) -> tuple[bytes, str]:
        root = re.sub(r"/(?:images/(?:generations|edits)|chat/completions)$", "", base.rstrip("/"), flags=re.I)
        endpoint = f"{root}/images/edits"
        ref_bytes, ref_mime, ref_name = ref_image
        eff_q = quality if (quality and quality != "auto") else ""
        # gpt-image 系列常用 low/medium/high/auto，若保存了旧 standard 则先不硬传以免部分中转校验拒绝
        if eff_q == "standard" and "gpt-image" in model.lower():
            eff_q = ""
        for include_size, include_q in ((True, bool(eff_q)), (True, False), (False, False)):
            fields = [("model", model), ("prompt", prompt), ("n", "1")]
            if include_size and size:
                fields.append(("size", size))
            if include_q and eff_q:
                fields.append(("quality", eff_q))
            body_bytes, content_type = self._build_multipart(fields, [("image", ref_name, ref_mime, ref_bytes)])
            req = urllib.request.Request(
                endpoint,
                data=body_bytes,
                headers={
                    "Content-Type": content_type,
                    "Accept": "application/json",
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": "ChaiChaiBot/1.0",
                },
                method="POST",
            )
            try:
                with _opener(proxy_url, endpoint).open(req, timeout=timeout) as resp:
                    data = json.loads(resp.read(24 * 1024 * 1024).decode("utf-8", errors="replace"))
                return self._extract_openai_image_data(data, proxy_url)
            except urllib.error.HTTPError as exc:
                err_raw = exc.read(4096).decode("utf-8", errors="replace")
                try:
                    err_msg = str((json.loads(err_raw).get("error") or {}).get("message") or err_raw[:160])
                except Exception:
                    err_msg = err_raw[:160]
                low_e = err_msg.lower()
                if exc.code == 400 and include_q and "quality" in low_e:
                    continue
                if exc.code == 400 and include_size and "size" in low_e:
                    continue
                raise ImageGenError(f"参考图生图返回 HTTP {exc.code}：{err_msg[:120]}") from None
            except Exception as exc:
                raise ImageGenError(f"参考图生图失败（{type(exc).__name__}）") from None
        raise ImageGenError("参考图生图失败")

    def _call_openai_images(
        self,
        base: str,
        api_key: str,
        model: str,
        prompt: str,
        size: str,
        quality: str,
        negative: str,
        proxy_url: str,
        timeout: int,
    ) -> tuple[bytes, str]:
        endpoint = base if base.endswith("/images/generations") else f"{base}/images/generations"
        payload: dict = {"model": model, "prompt": prompt, "n": 1}
        if size:
            payload["size"] = size
        if quality and quality != "auto" and not (quality == "standard" and "gpt-image" in model.lower()):
            payload["quality"] = quality
        if negative and any(tag in model.lower() for tag in ("flux", "sd", "kolors")):
            payload["negative_prompt"] = negative

        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with _opener(proxy_url, endpoint).open(req, timeout=timeout) as resp:
                data = json.loads(resp.read(24 * 1024 * 1024).decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            body = exc.read(4096).decode("utf-8", errors="replace")
            try:
                err_msg = str((json.loads(body).get("error") or {}).get("message") or body[:160])
            except Exception:
                err_msg = body[:160]
            raise ImageGenError(f"生图接口返回 HTTP {exc.code}：{err_msg[:120]}") from None
        except Exception as exc:
            raise ImageGenError(f"生图请求失败（{type(exc).__name__}）") from None

        items = data.get("data") or data.get("images") or []
        if not isinstance(items, list) or not items:
            raise ImageGenError("生图接口未返回图片数据")
        first = items[0] if isinstance(items[0], dict) else {}
        b64 = first.get("b64_json") or first.get("base64")
        if isinstance(b64, str) and b64.strip():
            return base64.b64decode(b64.strip()), "image/png"
        url = str(first.get("url") or "").strip()
        if url:
            return _download_image(url, proxy_url)
        raise ImageGenError("生图响应缺少 url / b64_json 字段")

    def _call_chat_image(
        self,
        base: str,
        api_key: str,
        model: str,
        prompt: str,
        proxy_url: str,
        timeout: int,
        *,
        ref_image: tuple[bytes, str, str] | None = None,
    ) -> tuple[bytes, str]:
        endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        if ref_image is not None:
            rb, rm, _ = ref_image
            b64_uri = f"data:{rm};base64,{base64.b64encode(rb).decode('ascii')}"
            user_content: str | list = [
                {"type": "image_url", "image_url": {"url": b64_uri}},
                {"type": "text", "text": f"Based on the exact mascot character in this reference image, generate an image: {prompt}"},
            ]
        else:
            user_content = f"Generate an image: {prompt}"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": user_content}],
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with _opener(proxy_url, endpoint).open(req, timeout=timeout) as resp:
                data = json.loads(resp.read(24 * 1024 * 1024).decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            raise ImageGenError(f"多模态生图 HTTP {exc.code}") from None
        except Exception as exc:
            raise ImageGenError(f"多模态生图请求失败（{type(exc).__name__}）") from None

        choice = ((data.get("choices") or [{}])[0]).get("message") or {}
        content = choice.get("content")
        # Support structured content arrays (OpenAI / Gemini relay)
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                img_obj = part.get("image_url") or {}
                u = str(img_obj.get("url") if isinstance(img_obj, dict) else img_obj or "").strip()
                if u.startswith("data:image/"):
                    m = _DATA_URI_RE.search(u)
                    if m:
                        return base64.b64decode(re.sub(r"\s+", "", m.group(2))), f"image/{m.group(1).lower()}"
                elif u.startswith(("http://", "https://")):
                    return _download_image(u, proxy_url)
            content = " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))

        # Support images array attached to message (some relays)
        for img_item in choice.get("images") or []:
            u = str(((img_item.get("image_url") or {}).get("url") if isinstance(img_item, dict) else "") or "")
            if u.startswith("data:image/"):
                m = _DATA_URI_RE.search(u)
                if m:
                    return base64.b64decode(re.sub(r"\s+", "", m.group(2))), f"image/{m.group(1).lower()}"
            elif u.startswith(("http://", "https://")):
                return _download_image(u, proxy_url)

        text = str(content or "")
        m_data = _DATA_URI_RE.search(text)
        if m_data:
            ext = m_data.group(1).lower()
            mime = "image/jpeg" if ext == "jpg" else f"image/{ext}"
            return base64.b64decode(re.sub(r"\s+", "", m_data.group(2))), mime
        m_md = _MD_IMG_URL_RE.search(text)
        if m_md:
            return _download_image(m_md.group(1), proxy_url)
        m_raw = _RAW_IMG_URL_RE.search(text)
        if m_raw:
            return _download_image(m_raw.group(0), proxy_url)
        raise ImageGenError("模型返回中未解析到图片内容（请确认模型支持出图）")
