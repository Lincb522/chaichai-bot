"""OpenAI 兼容 Chat Completions 客户端（纯标准库，支持推理模型预算自愈、SSE/数组兼容与自动拉取模型）。"""
from __future__ import annotations

import base64
import json
import logging
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import Config

log = logging.getLogger("chaichai.llm")

_JSON_OBJ_RE = re.compile(r"\{.*\}", re.S)
_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>\s*", re.I)
_IMAGE_MODEL_HINTS = (
    "image", "img", "dall-e", "dalle", "flux", "imagen", "sd-", "sdxl", "stable-diffusion",
    "midjourney", "mj-", "kolors", "recraft", "cogview", "wanx", "ideogram", "seedream",
    "qwen-image", "jimeng", "banana", "nanobanana", "hunyuan-image", "playground", "kling", "aurora",
)


class LLMError(RuntimeError):
    pass


def _build_models_candidates(base_url: str) -> list[str]:
    base = str(base_url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/images/generations", "/responses", "/completions", "/models"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
            break
    if not base:
        return []
    parts = urllib.parse.urlsplit(base)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise LLMError("Base URL 必须以 http:// 或 https:// 开头")
    cands = [f"{base}/models"]
    if not parts.path.rstrip("/").lower().endswith("/v1"):
        cands.append(f"{base}/v1/models")
    return cands


def _extract_model_ids(parsed) -> list[str]:
    items = []
    if isinstance(parsed, dict):
        if isinstance(parsed.get("data"), list):
            items = parsed["data"]
        elif isinstance(parsed.get("models"), list):
            items = parsed["models"]
    elif isinstance(parsed, list):
        items = parsed
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        mid = ""
        if isinstance(it, str):
            mid = it.strip()
        elif isinstance(it, dict):
            mid = str(it.get("id") or it.get("name") or it.get("model") or "").strip()
        if mid and mid not in seen:
            seen.add(mid)
            out.append(mid)
    return out


def fetch_available_models(
    base_url: str,
    api_key: str = "",
    *,
    proxy_url: str = "",
    prefer_image: bool = False,
    timeout_sec: int = 18,
) -> tuple[list[str], str]:
    """从 OpenAI 兼容 /models（或 Ollama 列表）拉取可用模型 ID 列表，永不回显 api_key。"""
    candidates = _build_models_candidates(base_url)
    if not candidates:
        raise LLMError("请先填写 Base URL")
    ctx = ssl.create_default_context()
    headers = {"Accept": "application/json", "User-Agent": "ChaiChaiBot/1.0"}
    clean_key = str(api_key or "").strip()
    if clean_key:
        headers["Authorization"] = f"Bearer {clean_key}"

    last_err = "未能获取模型列表"
    for endpoint in candidates:
        handlers: list = [urllib.request.HTTPSHandler(context=ctx)]
        low = endpoint.lower()
        p_url = str(proxy_url or "").strip()
        if p_url and not any(h in low for h in ("127.0.0.1", "localhost", "::1")):
            handlers.insert(0, urllib.request.ProxyHandler({"http": p_url, "https": p_url}))
        else:
            handlers.insert(0, urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(endpoint, headers=headers, method="GET")
        try:
            with opener.open(req, timeout=timeout_sec) as resp:
                raw = resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            models = _extract_model_ids(parsed)
            if prefer_image:
                models.sort(key=lambda m: (0 if any(h in m.lower() for h in _IMAGE_MODEL_HINTS) else 1, m.lower()))
            else:
                models.sort(key=lambda m: m.lower())
            return models, endpoint
        except urllib.error.HTTPError as exc:
            body = exc.read(1024).decode("utf-8", errors="replace")
            try:
                msg = str((json.loads(body).get("error") or {}).get("message") or "")
            except Exception:
                msg = ""
            last_err = f"HTTP {exc.code}" + (f"：{msg[:100]}" if msg else "")
            if exc.code == 404 and endpoint != candidates[-1]:
                continue
            raise LLMError(f"拉取模型失败（{last_err}）") from None
        except Exception as exc:
            last_err = type(exc).__name__
            if endpoint != candidates[-1]:
                continue
            raise LLMError(f"拉取模型网络错误（{last_err}）") from None
    raise LLMError(f"拉取模型失败（{last_err}）")


def _flatten_content(raw_content) -> str:
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        parts: list[str] = []
        for item in raw_content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") in {"thought", "reasoning", "thinking"}:
                    continue
                txt = item.get("text")
                if isinstance(txt, str):
                    parts.append(txt)
                elif isinstance(txt, dict) and isinstance(txt.get("value"), str):
                    parts.append(txt["value"])
        return "".join(parts)
    return ""


def _strip_think_tags(text: str) -> tuple[str, bool]:
    if not text:
        return "", False
    had_think = "<think>" in text.lower()
    cleaned = _THINK_TAG_RE.sub("", text)
    # 若模型输出未闭合的 <think>...（通常因 max_tokens 截断），避免把思考链当作正文吐给用户
    low = cleaned.lower()
    if "<think>" in low and "</think>" not in low:
        idx = low.find("<think>")
        cleaned = cleaned[:idx]
        had_think = True
    return cleaned.strip(), had_think


def _parse_sse_body(body: str) -> tuple[str, str, bool]:
    """解析部分中转站忽略 stream=false 时返回的 SSE 流。返回 (content, finish_reason, had_reasoning)。"""
    chunks: list[str] = []
    finish_reason = ""
    had_reasoning = False
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line.startswith("data:"):
            continue
        payload_s = line[5:].strip()
        if not payload_s or payload_s == "[DONE]":
            continue
        try:
            obj = json.loads(payload_s)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("error"):
            err = obj["error"]
            emsg = err.get("message") if isinstance(err, dict) else str(err)
            raise LLMError(f"上游返回错误：{str(emsg)[:140]}")
        if isinstance(obj, dict) and obj.get("type") == "response.output_text.delta" and isinstance(obj.get("delta"), str):
            chunks.append(obj["delta"])
            continue
        choices = obj.get("choices") if isinstance(obj, dict) else None
        if not isinstance(choices, list) or not choices:
            continue
        ch0 = choices[0] if isinstance(choices[0], dict) else {}
        if ch0.get("finish_reason"):
            finish_reason = str(ch0["finish_reason"])
        delta = ch0.get("delta") or ch0.get("message") or {}
        if isinstance(delta, dict):
            if delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking") or delta.get("thought"):
                had_reasoning = True
            txt = _flatten_content(delta.get("content"))
            if txt:
                chunks.append(txt)
    cleaned, had_think = _strip_think_tags("".join(chunks))
    return cleaned, finish_reason, had_reasoning or had_think


def _parse_chat_body(body: str, content_type: str = "") -> tuple[str, str, bool]:
    """解析 Chat Completions 响应（兼容伪 text/event-stream 头、标准 JSON、多模态数组、Responses output_text 与真 SSE 流）。"""
    stripped = body.lstrip()
    parsed = None
    if stripped.startswith(("{", "[")):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = None

    if parsed is None:
        looks_sse = (
            stripped.startswith(("data:", "event:", ":"))
            or ("text/event-stream" in (content_type or "").lower() and "\ndata:" in f"\n{body}")
        )
        if looks_sse:
            return _parse_sse_body(body)
        if stripped.startswith(("<html", "<!doctype", "<!DOCTYPE")):
            raise LLMError("接口返回了 HTML 网页而非 JSON，请检查 Base URL 是否漏填 /v1")
        raise LLMError("接口返回了非 JSON 内容，请检查 Base URL 或中转站状态")

    if not isinstance(parsed, dict):
        raise LLMError("接口返回 JSON 结构异常（非对象）")

    if parsed.get("error"):
        err = parsed["error"]
        emsg = err.get("message") if isinstance(err, dict) else str(err)
        raise LLMError(f"上游返回错误：{str(emsg)[:140]}")

    usage = parsed.get("usage") if isinstance(parsed.get("usage"), dict) else {}
    cdet = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
    usage_has_reasoning = int(cdet.get("reasoning_tokens") or 0) > 0

    choices = parsed.get("choices")
    if isinstance(choices, list) and choices:
        ch0 = choices[0] if isinstance(choices[0], dict) else {}
        fin = str(ch0.get("finish_reason") or "")
        msg = ch0.get("message") or ch0.get("delta") or {}
        if isinstance(msg, dict):
            had_r = bool(
                msg.get("reasoning_content")
                or msg.get("reasoning")
                or msg.get("thinking")
                or msg.get("thought")
                or usage_has_reasoning
            )
            txt = _flatten_content(msg.get("content"))
            if not txt and isinstance(ch0.get("text"), str):
                txt = ch0["text"]
            cleaned, had_think = _strip_think_tags(txt)
            return cleaned, fin, had_r or had_think
        if isinstance(ch0.get("text"), str):
            cleaned, had_think = _strip_think_tags(ch0["text"])
            return cleaned, fin, usage_has_reasoning or had_think

    # Fallback for OpenAI Responses API style relay
    if isinstance(parsed.get("output_text"), str) and parsed["output_text"].strip():
        cleaned, had_think = _strip_think_tags(parsed["output_text"])
        return cleaned, "stop", usage_has_reasoning or had_think

    keys = ",".join(list(parsed.keys())[:8])
    raise LLMError(f"响应缺少 choices 字段（keys={keys or 'empty'}）")


class LLMClient:
    def __init__(self, config: Config):
        self.config = config

    @property
    def ready(self) -> bool:
        return self.config.llm_ready

    def _endpoint_candidates(self) -> list[str]:
        base = self.config.llm_base_url.strip().rstrip("/")
        if base.endswith("/chat/completions"):
            return [base]
        parts = urllib.parse.urlsplit(base)
        cands = [base + "/chat/completions"]
        if not parts.path.rstrip("/").lower().endswith("/v1"):
            cands.append(base + "/v1/chat/completions")
        return cands

    def _opener(self, target_url: str) -> urllib.request.OpenerDirector:
        ctx = ssl.create_default_context()
        handlers: list = [urllib.request.HTTPSHandler(context=ctx)]
        proxy = self.config.llm_proxy_url.strip()
        low = target_url.lower()
        if proxy and not any(h in low for h in ("127.0.0.1", "localhost", "::1")):
            handlers.insert(0, urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        else:
            handlers.insert(0, urllib.request.ProxyHandler({}))
        return urllib.request.build_opener(*handlers)

    def chat(
        self,
        messages: list[dict],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
        timeout_sec: int | None = None,
        retry_on_timeout: bool = True,
        _reasoning_retried: bool = False,
    ) -> str:
        if not self.ready:
            raise LLMError("llm_not_configured")
        eff_max = int(max_tokens or self.config.llm_max_tokens)
        payload: dict = {
            "model": model or self.config.llm_model,
            "messages": messages,
            "temperature": self.config.llm_temperature if temperature is None else temperature,
            "max_tokens": eff_max,
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        # None 表示未显式指定，采用配置中的默认思考等级；"" 表示强制不传（也用于 400/422 剥离重试避免死循环）
        eff_effort = str(self.config.llm_reasoning_effort if reasoning_effort is None else reasoning_effort).strip().lower()
        if eff_effort in {"none", "minimal", "low", "medium", "high"}:
            payload["reasoning_effort"] = eff_effort
        else:
            eff_effort = ""
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        timeout = timeout_sec or self.config.llm_timeout_sec
        endpoints = self._endpoint_candidates()

        body = ""
        ctype = ""
        for idx, endpoint in enumerate(endpoints):
            move_next_endpoint = False
            for attempt in range(3):
                req = urllib.request.Request(
                    endpoint,
                    data=raw,
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "User-Agent": "ChaiChaiBot/1.0",
                        "Authorization": f"Bearer {self.config.llm_api_key}",
                    },
                    method="POST",
                )
                try:
                    with self._opener(endpoint).open(req, timeout=timeout) as resp:
                        ctype = resp.headers.get("Content-Type") or ""
                        body = resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
                    if idx + 1 < len(endpoints) and body.lstrip().startswith(("<html", "<!doctype", "<!DOCTYPE")):
                        move_next_endpoint = True
                    break
                except urllib.error.HTTPError as exc:
                    err_body = exc.read(1024).decode("utf-8", errors="replace")
                    if exc.code == 404 and idx + 1 < len(endpoints):
                        move_next_endpoint = True
                        break
                    if exc.code in {429, 502, 503, 504} and attempt < 2:
                        delay = 1.2 * (attempt + 1)
                        log.info("LLM transient HTTP %s, retry %d/2 in %.1fs", exc.code, attempt + 1, delay)
                        time.sleep(delay)
                        continue
                    if (json_mode or eff_effort) and exc.code in {400, 422}:
                        return self.chat(
                            messages,
                            model=model,
                            temperature=temperature,
                            max_tokens=eff_max,
                            json_mode=False if not eff_effort else json_mode,
                            reasoning_effort="",
                            timeout_sec=timeout,
                            retry_on_timeout=retry_on_timeout,
                            _reasoning_retried=_reasoning_retried,
                        )
                    try:
                        emsg = str((json.loads(err_body).get("error") or {}).get("message") or "")
                    except Exception:
                        emsg = ""
                    log.warning("LLM HTTP error %s: %s", exc.code, emsg[:120])
                    raise LLMError(f"HTTP {exc.code}" + (f"：{emsg[:100]}" if emsg else "")) from None
                except Exception as exc:
                    if retry_on_timeout and attempt < 1 and isinstance(exc, (urllib.error.URLError, TimeoutError, OSError)):
                        log.info("LLM transient %s, retrying once", type(exc).__name__)
                        time.sleep(1.0)
                        continue
                    log.warning("LLM request error: %s", type(exc).__name__)
                    raise LLMError(f"网络请求失败（{type(exc).__name__}）") from None
            if not move_next_endpoint:
                break

        text, finish_reason, had_reasoning = _parse_chat_body(body, ctype)
        if not text:
            # 推理模型（如 DeepSeek thinking / Gemini thinking / o-series）思考链可能吃光 max_tokens，自动扩容重试一次
            if retry_on_timeout and not _reasoning_retried and eff_max < 8192 and (had_reasoning or finish_reason == "length"):
                boosted = min(8192, max(2048, eff_max * 2))
                log.info("reasoning model exhausted max_tokens=%s, retrying with %s", eff_max, boosted)
                return self.chat(
                    messages,
                    model=model,
                    temperature=temperature,
                    max_tokens=boosted,
                    json_mode=json_mode,
                    reasoning_effort=eff_effort,
                    timeout_sec=max(timeout, 60),
                    _reasoning_retried=True,
                )
            if had_reasoning or finish_reason == "length":
                raise LLMError(f"模型思考内容耗尽了 max_tokens({eff_max})，请在后台调大默认 Max Tokens（如 2048）")
            raise LLMError("模型返回正文为空")
        return text

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        timeout_sec: int = 22,
    ) -> dict | None:
        text = self.chat(
            messages,
            model=model or self.config.effective_gate_model,
            temperature=0.0,
            max_tokens=600,
            json_mode=True,
            reasoning_effort="none",
            timeout_sec=timeout_sec,
        )
        try:
            obj = json.loads(text)
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            m = _JSON_OBJ_RE.search(text)
            if not m:
                return None
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None

    def chat_vision(
        self,
        system_prompt: str,
        user_text: str,
        image_bytes: bytes,
        *,
        mime_type: str = "image/jpeg",
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_sec: int = 60,
    ) -> str:
        """OpenAI 兼容多模态识图问答（支持图片 data URI）。"""
        if not self.ready:
            raise LLMError("llm_not_configured")
        if not image_bytes:
            raise LLMError("图片内容为空")
        clean_mime = mime_type if str(mime_type or "").startswith("image/") else "image/jpeg"
        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_uri = f"data:{clean_mime};base64,{b64}"
        messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text or "请帮我看看这张图里显示的内容，如果是软件报错或设置问题请给出排查建议。"},
                    {"type": "image_url", "image_url": {"url": data_uri, "detail": "auto"}},
                ],
            },
        ]
        return self.chat(
            messages,
            model=(model or "").strip() or self.config.llm_model,
            temperature=0.35 if temperature is None else temperature,
            max_tokens=max_tokens or max(900, self.config.llm_max_tokens),
            timeout_sec=max(30, int(timeout_sec)),
        )
