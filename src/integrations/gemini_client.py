"""Google Gemini API client — used as a text and tool-using fallback when
Anthropic is unavailable or when the user wants to save Claude credits.

Provides:
  - complete() — plain text, mirrors ClaudeClient.complete()
  - complete_with_tools() — function calling, mirrors
    ClaudeClient.complete_with_tools() by translating Claude's
    `input_schema` to Gemini's `functionDeclarations` and wrapping the
    response in Anthropic-compatible duck-typed Message/Block objects.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

import aiohttp
import structlog

log = structlog.get_logger()


_MODEL_CANDIDATES = (
    # Lite first — higher free-tier quotas, fewer 429s under family usage.
    # NB: 2026-09 выпилили «gemini-flash-lite-latest» и всю «gemini-1.5-*»
    # линейку. 2026-12 ушли «gemini-2.0-flash-lite» и «gemini-2.0-flash-001».
    # Живые на free-tier: 2.5-lite, 2.5-flash, 2.0-flash (raw alias), 2.5-pro.
    "gemini-2.5-flash-lite",
    # Then full flash variants (lower quota, чаще 429 на free)
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    # Pro в самом хвосте — узкая квота
    "gemini-2.5-pro",
)

# Устаревшие имена которые Google больше не резолвит. Если пользователь
# в env поставил такой — молча подменяем на живой ближайший аналог,
# чтобы не тратить один вызов на 404.
_DEPRECATED_MODEL_MAP = {
    "gemini-flash-lite-latest": "gemini-2.5-flash-lite",
    "gemini-1.5-flash": "gemini-2.5-flash-lite",
    "gemini-1.5-flash-latest": "gemini-2.5-flash-lite",
    "gemini-1.5-flash-002": "gemini-2.5-flash-lite",
    "gemini-1.5-pro": "gemini-2.5-pro",
    "gemini-1.5-pro-latest": "gemini-2.5-pro",
    "gemini-1.5-pro-002": "gemini-2.5-pro",
    # 2026-12 Google деприкейтил 2.0-flash-lite и 2.0-flash-001.
    "gemini-2.0-flash-lite": "gemini-2.5-flash-lite",
    "gemini-2.0-flash-lite-001": "gemini-2.5-flash-lite",
    "gemini-2.0-flash-001": "gemini-2.0-flash",
}


def _canonical_model(name: str) -> str:
    n = (name or "").strip().replace("models/", "")
    return _DEPRECATED_MODEL_MAP.get(n, n)


async def discover_models(api_key: str) -> list[str]:
    """Call /v1beta/models to get the actual list this key can use."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                if resp.status >= 400:
                    return []
                data = await resp.json()
    except Exception:
        log.exception("gemini_discover_failed")
        return []
    out = []
    for m in data.get("models") or []:
        name = (m.get("name") or "").replace("models/", "")
        methods = m.get("supportedGenerationMethods") or []
        if "generateContent" in methods and "gemini" in name:
            out.append(name)
    return out


# ─── Anthropic-shape duck types ─────────────────────────────────────────

class _TextBlock:
    type = "text"
    def __init__(self, text: str) -> None:
        self.text = text


class _ToolUseBlock:
    type = "tool_use"
    def __init__(self, name: str, tool_input: dict, block_id: str) -> None:
        self.name = name
        self.input = tool_input
        self.id = block_id


class _Usage:
    def __init__(self, input_tokens: int = 0, output_tokens: int = 0) -> None:
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cache_creation_input_tokens = 0
        self.cache_read_input_tokens = 0


class _GeminiMessage:
    role = "assistant"
    def __init__(self, content: list, stop_reason: str, usage: _Usage) -> None:
        self.content = content
        self.stop_reason = stop_reason
        self.usage = usage


class GeminiClient:
    def __init__(self, api_key: str, model: str = "gemini-1.5-flash",
                 extra_keys: list[str] | None = None) -> None:
        # First key is the primary; extras are tried in order on
        # 429/403/permission errors (multi-account quota pooling).
        self.api_keys: list[str] = [api_key] + [k for k in (extra_keys or []) if k]
        self.api_key = api_key  # backward compat for callers reading .api_key
        raw = (model or "").strip().replace("models/", "")
        self.model = _canonical_model(raw)
        if raw and raw != self.model:
            log.warning(
                "gemini_model_migrated_from_deprecated",
                from_=raw, to=self.model,
            )
        self._working_model: str | None = None
        self._working_key_idx: int = 0

    @classmethod
    def from_settings(cls, settings: Any) -> "GeminiClient | None":
        key = getattr(settings, "gemini_api_key", "")
        model = getattr(settings, "gemini_model", "gemini-2.5-flash-lite")
        extras_raw = getattr(settings, "gemini_api_keys", "") or ""
        extras = [k.strip() for k in extras_raw.split(",") if k.strip()]
        if not key:
            if not extras:
                return None
            key = extras.pop(0)
        return cls(key, model, extra_keys=extras)

    async def complete(
        self,
        model: str | None = None,
        system: str = "",
        messages: list[dict] | None = None,
        max_tokens: int = 1024,
        **_: Any,
    ) -> str:
        """Mimic ClaudeClient.complete. Tries configured model first;
        on 404 (model deprecated/renamed) falls through the candidate
        list and caches the first model that responds."""
        contents: list[dict] = []
        for m in messages or []:
            role = "user" if m.get("role") == "user" else "model"
            text = m.get("content", "")
            if isinstance(text, list):
                text = " ".join(
                    b.get("text", "") for b in text
                    if isinstance(b, dict) and b.get("type") == "text"
                )
            contents.append({"role": role, "parts": [{"text": str(text)}]})
        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.7},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        # Build the try-order: caller-provided > cached working > configured > candidates
        seen: list[str] = []
        for m in (model, self._working_model, self.model, *_MODEL_CANDIDATES):
            if m and m not in seen:
                seen.append(m)

        last_err = "no models attempted"
        async with aiohttp.ClientSession() as session:
            # Iterate keys × models. Stop at first success.
            for key_idx, key in enumerate(self.api_keys):
                for m in seen:
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/"
                        f"models/{m}:generateContent?key={key}"
                    )
                    try:
                        async with session.post(url, json=body) as resp:
                            if resp.status == 404:
                                last_err = f"key#{key_idx} {m}: not found"
                                continue
                            if resp.status in (429, 403):
                                last_err = f"key#{key_idx} {m}: HTTP {resp.status}"
                                # Try the next model on the SAME key —
                                # free-tier quotas are per-model, lighter
                                # variants may still have budget.
                                continue
                            if resp.status >= 400:
                                err = await resp.text()
                                last_err = f"key#{key_idx} {m}: HTTP {resp.status}: {err[:120]}"
                                continue
                            data = await resp.json()
                        self._working_model = m
                        self._working_key_idx = key_idx
                        try:
                            return data["candidates"][0]["content"]["parts"][0]["text"]
                        except (KeyError, IndexError):
                            log.warning("gemini_empty_response", model=m, payload=str(data)[:200])
                            return ""
                    except Exception as e:
                        last_err = f"key#{key_idx} {m}: {e}"
                        continue
        raise RuntimeError(f"Gemini: all keys×models failed. Last: {last_err[:200]}")

    async def complete_stream(
        self,
        model: str | None = None,
        system: str = "",
        messages: list[dict] | None = None,
        max_tokens: int = 1024,
        **_: Any,
    ):
        """Streaming версия complete. Async generator: yields text chunks
        по мере поступления. Использует streamGenerateContent + alt=sse."""
        contents: list[dict] = []
        for m in messages or []:
            role = "user" if m.get("role") == "user" else "model"
            text = m.get("content", "")
            if isinstance(text, list):
                text = " ".join(
                    b.get("text", "") for b in text
                    if isinstance(b, dict) and b.get("type") == "text"
                )
            contents.append({"role": role, "parts": [{"text": str(text)}]})
        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.5},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        seen: list[str] = []
        for m in (model, self._working_model, self.model, *_MODEL_CANDIDATES):
            if m and m not in seen:
                seen.append(m)

        last_err = "no models attempted"
        async with aiohttp.ClientSession() as session:
            for key_idx, key in enumerate(self.api_keys):
                for m in seen:
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/"
                        f"models/{m}:streamGenerateContent?alt=sse&key={key}"
                    )
                    try:
                        async with session.post(url, json=body) as resp:
                            if resp.status == 404:
                                last_err = f"key#{key_idx} {m}: not found"
                                continue
                            if resp.status >= 400:
                                err = await resp.text()
                                last_err = f"key#{key_idx} {m}: HTTP {resp.status}: {err[:120]}"
                                continue
                            self._working_model = m
                            self._working_key_idx = key_idx
                            # BUG FIX: раньше читали `async for raw in resp.content`
                            # что использует StreamReader.readline с лимитом 64KB.
                            # Крупные Gemini SSE payload'ы (длинный текст, tool
                            # calls) регулярно >64KB → ValueError и обрыв стрима.
                            # Читаем чанками и парсим SSE-события вручную.
                            buffer = b""
                            async for raw in resp.content.iter_chunked(65536):
                                buffer += raw
                                while b"\n\n" in buffer:
                                    event, buffer = buffer.split(b"\n\n", 1)
                                    try:
                                        text_ev = event.decode("utf-8", errors="ignore")
                                    except Exception:
                                        continue
                                    # SSE-событие может состоять из нескольких строк
                                    for line in text_ev.split("\n"):
                                        line = line.strip()
                                        if not line or not line.startswith("data:"):
                                            continue
                                        payload = line[5:].strip()
                                        if payload == "[DONE]":
                                            return
                                        try:
                                            chunk = json.loads(payload)
                                        except Exception:
                                            continue
                                        try:
                                            parts = chunk["candidates"][0]["content"]["parts"]
                                            for p in parts:
                                                t = p.get("text", "")
                                                if t:
                                                    yield t
                                        except (KeyError, IndexError):
                                            continue
                            return
                    except Exception as e:
                        last_err = f"key#{key_idx} {m}: {e}"
                        continue
        raise RuntimeError(f"Gemini stream: all keys×models failed. Last: {last_err[:200]}")

    async def embed(self, text: str, model: str = "text-embedding-004") -> list[float]:
        """Gemini embeddings — 768-dim вектор для семантического поиска."""
        if not text:
            return []
        body = {
            "content": {"parts": [{"text": text[:8000]}]},
        }
        async with aiohttp.ClientSession() as session:
            for key in self.api_keys:
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/"
                    f"models/{model}:embedContent?key={key}"
                )
                try:
                    async with session.post(url, json=body) as resp:
                        if resp.status >= 400:
                            continue
                        data = await resp.json()
                    values = data.get("embedding", {}).get("values") or []
                    if values:
                        return list(values)
                except Exception:
                    continue
        return []

    # ─── Vision (multimodal) ─────────────────────────────────────────

    async def vision_complete(
        self,
        image_path: str,
        prompt: str,
        system: str = "",
        max_tokens: int = 1024,
    ) -> str:
        """Read an image + describe / OCR it. Used for medical scans,
        prescriptions, lab results, etc. Tries each key × multimodal-capable
        model until one returns content."""
        import base64
        import mimetypes
        import os as _os

        if not _os.path.exists(image_path):
            raise RuntimeError(f"vision: file missing {image_path}")
        with open(image_path, "rb") as f:
            raw = f.read()
        mime = mimetypes.guess_type(image_path)[0] or "image/jpeg"
        b64 = base64.b64encode(raw).decode("ascii")

        contents: list[dict] = [{
            "role": "user",
            "parts": [
                {"inline_data": {"mime_type": mime, "data": b64}},
                {"text": prompt},
            ],
        }]
        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.4},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        # Only models with vision support — lite variants and flash.
        # NB: Google периодически депрекейтит vision-модели. 2026-09 ушёл
        # gemini-flash-lite-latest, 2026-12 — gemini-2.0-flash-lite,
        # gemini-2.0-flash-001 И gemini-2.0-flash (raw). Все 2.0-flash-*
        # умерли. Живые на free-tier vision = только 2.5-линейка.
        vision_models = (
            "gemini-2.5-flash-lite",
            "gemini-2.5-flash",
            "gemini-2.5-pro",
        )

        last_err = "no models attempted"
        async with aiohttp.ClientSession() as session:
            for key_idx, key in enumerate(self.api_keys):
                for m in vision_models:
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/"
                        f"models/{m}:generateContent?key={key}"
                    )
                    try:
                        async with session.post(url, json=body) as resp:
                            if resp.status >= 400:
                                err = await resp.text()
                                last_err = f"key#{key_idx} {m}: HTTP {resp.status}: {err[:120]}"
                                continue
                            data = await resp.json()
                        try:
                            return data["candidates"][0]["content"]["parts"][0]["text"]
                        except (KeyError, IndexError):
                            log.warning("gemini_vision_empty", model=m)
                            return ""
                    except Exception as e:
                        last_err = f"key#{key_idx} {m}: {e}"
                        continue
        raise RuntimeError(f"Gemini vision: {last_err[:200]}")

    # ─── Audio transcription ─────────────────────────────────────────

    async def transcribe_audio(
        self, audio_path: str, mime: str = "audio/ogg", max_tokens: int = 800,
    ) -> str:
        """Транскрибация аудио (Telegram voice message = .ogg + opus)."""
        import base64, os as _os
        if not _os.path.exists(audio_path):
            raise RuntimeError(f"transcribe: file missing {audio_path}")
        with open(audio_path, "rb") as f:
            raw = f.read()
        b64 = base64.b64encode(raw).decode("ascii")
        contents = [{
            "role": "user",
            "parts": [
                {"inline_data": {"mime_type": mime, "data": b64}},
                {"text": "Transcribe this voice message exactly as spoken. Return only the transcript in the original language (Russian/Ukrainian), no commentary."},
            ],
        }]
        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.1},
        }
        audio_models = (
            "gemini-2.5-flash-lite",
            "gemini-2.5-flash",
            "gemini-2.0-flash",
        )
        last_err = "no models attempted"
        async with aiohttp.ClientSession() as session:
            for key_idx, key in enumerate(self.api_keys):
                for m in audio_models:
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/"
                        f"models/{m}:generateContent?key={key}"
                    )
                    try:
                        async with session.post(url, json=body) as resp:
                            if resp.status >= 400:
                                err = await resp.text()
                                last_err = f"key#{key_idx} {m}: HTTP {resp.status}: {err[:120]}"
                                continue
                            data = await resp.json()
                        try:
                            return data["candidates"][0]["content"]["parts"][0]["text"]
                        except (KeyError, IndexError):
                            return ""
                    except Exception as e:
                        last_err = f"key#{key_idx} {m}: {e}"
                        continue
        raise RuntimeError(f"Gemini transcribe: {last_err[:200]}")

    # ─── Tool calling (Claude-compatible adapter) ─────────────────────

    @staticmethod
    def _sanitize_schema(schema: Any) -> Any:
        """Strip JSON Schema features Gemini rejects: additionalProperties,
        $schema, $id, empty-string enum values, and unknown keywords."""
        if not isinstance(schema, dict):
            return schema
        allowed = {
            "type", "properties", "required", "description", "items",
            "enum", "format", "minimum", "maximum", "nullable",
            "example", "default", "anyOf", "oneOf",
        }
        out: dict[str, Any] = {}
        for k, v in schema.items():
            if k not in allowed:
                continue
            if k == "enum" and isinstance(v, list):
                v = [x for x in v if x not in ("", None)]
                if not v:
                    continue
            if k == "properties" and isinstance(v, dict):
                v = {pk: GeminiClient._sanitize_schema(pv) for pk, pv in v.items()}
            elif k == "items":
                v = GeminiClient._sanitize_schema(v)
            elif k in ("anyOf", "oneOf") and isinstance(v, list):
                v = [GeminiClient._sanitize_schema(x) for x in v]
            out[k] = v
        return out

    @staticmethod
    def _translate_tools(claude_tools: list[dict]) -> list[dict]:
        """Convert Claude tool defs (`name`/`description`/`input_schema`)
        to Gemini function declarations."""
        decls = []
        for t in claude_tools or []:
            schema = t.get("input_schema") or {"type": "object", "properties": {}}
            decls.append({
                "name": t.get("name", ""),
                "description": (t.get("description") or "")[:1024],
                "parameters": GeminiClient._sanitize_schema(schema),
            })
        return [{"functionDeclarations": decls}] if decls else []

    @staticmethod
    def _translate_messages_with_tools(messages: list[dict]) -> list[dict]:
        """Translate Claude-style message history (which may include
        tool_result blocks) to Gemini contents.

        Handles both dict-form blocks and duck-typed _TextBlock/_ToolUseBlock
        instances that AltronAgent stores back into history verbatim.
        Also maps tool_use_id → tool name so functionResponse can carry the
        function name Gemini expects.
        """
        def _btype(b: Any) -> str:
            if isinstance(b, dict):
                return b.get("type", "")
            return getattr(b, "type", "")

        def _bget(b: Any, key: str, default=None):
            if isinstance(b, dict):
                return b.get(key, default)
            return getattr(b, key, default)

        id_to_name: dict[str, str] = {}
        for m in messages or []:
            content = m.get("content", "")
            if not isinstance(content, list):
                continue
            for block in content:
                if _btype(block) == "tool_use":
                    tid = _bget(block, "id", "") or ""
                    tname = _bget(block, "name", "") or ""
                    if tid and tname:
                        id_to_name[tid] = tname

        contents: list[dict] = []
        for m in messages or []:
            role = m.get("role", "user")
            # BUG FIX: раньше любая роль отличная от "user" мапилась в
            # "model". "system" сообщения переносились в "model" turn —
            # Gemini возвращал 400. Теперь system идёт в systemInstruction
            # выше по стеку, здесь мы его просто пропускаем.
            if role == "system":
                continue
            if role == "user":
                gem_role = "user"
            elif role == "assistant" or role == "model":
                gem_role = "model"
            else:
                gem_role = "user"  # неизвестная роль → user (безопаснее)
            content = m.get("content", "")
            if isinstance(content, str):
                contents.append({"role": gem_role, "parts": [{"text": content}]})
                continue
            parts: list[dict] = []
            for block in (content if isinstance(content, list) else []):
                btype = _btype(block)
                if btype == "text":
                    parts.append({"text": _bget(block, "text", "") or ""})
                elif btype == "tool_use":
                    parts.append({"functionCall": {
                        "name": _bget(block, "name", "") or "",
                        "args": _bget(block, "input", {}) or {},
                    }})
                elif btype == "tool_result":
                    val = _bget(block, "content", "")
                    if isinstance(val, list):
                        val = " ".join(
                            (b.get("text", "") if isinstance(b, dict) else "")
                            for b in val
                        )
                    tuid = _bget(block, "tool_use_id", "") or ""
                    fname = id_to_name.get(tuid) or (tuid[:60] if tuid else "tool")
                    parts.append({"functionResponse": {
                        "name": fname,
                        "response": {"result": str(val)},
                    }})
            if parts:
                contents.append({"role": gem_role, "parts": parts})
        return contents

    async def complete_with_tools(
        self,
        model: str | None = None,
        system: str = "",
        messages: list[dict] | None = None,
        tools: list[dict] | None = None,
        max_tokens: int = 2048,
        **_: Any,
    ) -> _GeminiMessage:
        """Mimic ClaudeClient.complete_with_tools. Returns a duck-typed
        Message object so callers iterating over .content / .stop_reason
        work without changes."""
        contents = self._translate_messages_with_tools(messages or [])
        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.4},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        gem_tools = self._translate_tools(tools or [])
        if gem_tools:
            body["tools"] = gem_tools

        seen: list[str] = []
        for m in (model, self._working_model, self.model, *_MODEL_CANDIDATES):
            if m and m not in seen:
                seen.append(m)

        # Per-key status counters so we can tell whether the key is
        # quota-limited (429), permission-denied (403), wrong model name
        # (404), or something else.
        key_stats: list[dict[str, int]] = [
            {"429": 0, "403": 0, "404": 0, "other": 0, "first_err": ""}
            for _ in self.api_keys
        ]
        data = None
        async with aiohttp.ClientSession() as session:
            outer_break = False
            for key_idx, key in enumerate(self.api_keys):
                for m in seen:
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/"
                        f"models/{m}:generateContent?key={key}"
                    )
                    try:
                        async with session.post(url, json=body) as resp:
                            st = key_stats[key_idx]
                            if resp.status == 404:
                                st["404"] += 1
                                continue
                            if resp.status == 429:
                                st["429"] += 1
                                if not st["first_err"]:
                                    st["first_err"] = f"429 on {m}"
                                continue
                            if resp.status == 403:
                                st["403"] += 1
                                if not st["first_err"]:
                                    err_text = await resp.text()
                                    st["first_err"] = f"403 on {m}: {err_text[:120]}"
                                continue
                            if resp.status >= 400:
                                st["other"] += 1
                                err_text = await resp.text()
                                log.warning(
                                    "gemini_tools_http_error",
                                    model=m, status=resp.status, body=err_text[:600],
                                )
                                if not st["first_err"]:
                                    st["first_err"] = f"HTTP {resp.status} on {m}: {err_text[:400]}"
                                # 400 = bad body (наш schema/содержимое сломано).
                                # Другие модели ту же ошибку тоже вернут —
                                # прерываем перебор чтобы не тратить секунды.
                                if resp.status == 400:
                                    raise RuntimeError(
                                        f"Gemini tool-use bad request on {m}: {err_text[:400]}"
                                    )
                                continue
                            data = await resp.json()
                        self._working_model = m
                        self._working_key_idx = key_idx
                        outer_break = True
                        break
                    except Exception as e:
                        key_stats[key_idx]["other"] += 1
                        if not key_stats[key_idx]["first_err"]:
                            key_stats[key_idx]["first_err"] = f"{m}: {e}"
                        continue
                if outer_break:
                    break
            if data is None:
                summary = " | ".join(
                    f"key#{i}: 429×{s['429']} 403×{s['403']} 404×{s['404']} other×{s['other']}"
                    + (f" [{s['first_err']}]" if s['first_err'] else "")
                    for i, s in enumerate(key_stats)
                )
                raise RuntimeError(f"Gemini tool-use: {summary[:800]}")

        # Translate Gemini response → Anthropic-shape Message
        cand = (data.get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts") or []
        blocks: list = []
        has_tool_call = False
        for p in parts:
            if "text" in p:
                blocks.append(_TextBlock(p["text"]))
            elif "functionCall" in p:
                fc = p["functionCall"]
                blocks.append(_ToolUseBlock(
                    name=fc.get("name", ""),
                    tool_input=fc.get("args", {}) or {},
                    block_id=f"toolu_{uuid.uuid4().hex[:12]}",
                ))
                has_tool_call = True
        if not blocks:
            blocks.append(_TextBlock(""))
        stop_reason = "tool_use" if has_tool_call else "end_turn"
        usage_meta = data.get("usageMetadata") or {}
        usage = _Usage(
            input_tokens=usage_meta.get("promptTokenCount", 0),
            output_tokens=usage_meta.get("candidatesTokenCount", 0),
        )
        return _GeminiMessage(blocks, stop_reason, usage)
