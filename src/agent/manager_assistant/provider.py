"""LLM provider adapters (mock_offline default, Gemini, OpenAI) via httpx + cached model-exists check.

MODEL RULE:
- Model names are configurable **ONLY through `.env`** (`KITCHENIQ_LLM_MODEL`).
- API request bodies and chat prompts can NEVER override the provider, model, or key.
- Verified defaults from official docs:
    * Gemini (`ai.google.dev`): ``gemini-3.5-flash-lite`` (`gemini-2.0-flash` shut down June 2026)
    * OpenAI (`platform.openai.com`): ``gpt-5.4-mini``
"""

from __future__ import annotations

import copy
import logging
import os
import time
from typing import Any

import httpx

from src.agent.manager_assistant.verifier import redact_secrets

logger = logging.getLogger(__name__)


RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
MAX_HTTP_RETRIES = 2
DEFAULT_BACKOFF_BASE_S = 1.0


def is_retryable_llm_error(exc: Exception) -> bool:
    """True for HTTP 429 or 5xx status errors."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return False
    status = exc.response.status_code
    return isinstance(status, int) and (status == 429 or 500 <= status < 600)


def _post_with_retry(
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any],
    timeout: float = 20.0,
    max_retries: int = MAX_HTTP_RETRIES,
    backoff_base_s: float = DEFAULT_BACKOFF_BASE_S,
) -> httpx.Response:
    """POST to LLM API, retrying up to ``max_retries`` times on HTTP 429 / 5xx with exponential backoff."""
    attempt = 0
    while True:
        resp = httpx.post(url, headers=headers, json=json_body, timeout=timeout)
        status = resp.status_code
        is_busy = isinstance(status, int) and (status == 429 or 500 <= status < 600)
        if is_busy and attempt < max_retries:
            wait_s = backoff_base_s * (2 ** attempt)
            logger.warning(
                "LLM API returned HTTP %s (attempt %d/%d); retrying in %.2fs.",
                status, attempt + 1, max_retries + 1, wait_s,
            )
            if wait_s > 0:
                time.sleep(wait_s)
            attempt += 1
            continue
        resp.raise_for_status()
        return resp


def format_llm_error(exc: Exception) -> str:
    """Format HTTP status and API error message safely (never includes keys or headers)."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        api_msg = ""
        try:
            body = exc.response.json()
            if isinstance(body, dict):
                err = body.get("error")
                if isinstance(err, dict):
                    api_msg = str(err.get("message") or "").strip()
                elif err is not None:
                    api_msg = str(err).strip()
        except Exception:
            api_msg = (exc.response.text or "").strip()
        api_msg = redact_secrets(api_msg.replace("\n", " "))[:240]
        if api_msg:
            return f"HTTP {status}: {api_msg}"
        return f"HTTP {status}"
    return f"{type(exc).__name__}: {redact_secrets(str(exc))[:180]}"

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"

_MODEL_CHECK_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SECONDS = 300.0


def get_assistant_llm_config() -> dict[str, Any]:
    """Read provider/model config strictly from environment (never exposes the API key)."""
    provider = (os.environ.get("KITCHENIQ_LLM_PROVIDER", "mock_offline") or "mock_offline").strip().lower()
    api_key = os.environ.get("KITCHENIQ_LLM_API_KEY", "").strip()
    model_env = os.environ.get("KITCHENIQ_LLM_MODEL", "").strip()

    if provider in ("gemini", "openai") and api_key:
        default_m = DEFAULT_GEMINI_MODEL if provider == "gemini" else DEFAULT_OPENAI_MODEL
        model = model_env or default_m
        return {
            "provider": provider,
            "configured": True,
            "model": model,
            "model_source": ".env (KITCHENIQ_LLM_MODEL)" if model_env else f"verified default ({default_m})",
            "mode_label": f"{provider.capitalize()} ({model}) + Numeric Verifier",
        }

    return {
        "provider": "mock_offline",
        "configured": False,
        "model": "mock_offline",
        "model_source": "offline default (no API key set)",
        "mode_label": "Offline Mock (no LLM key configured)",
    }


def check_configured_model_exists(*, force_refresh: bool = False) -> dict[str, Any]:
    """Verify configured model exists on provider API (cached 5 min; skipped in mock_offline)."""
    cfg = get_assistant_llm_config()
    if not cfg["configured"]:
        return {
            **cfg,
            "model_exists": None,
            "model_status_message": (
                "Offline mock active (no KITCHENIQ_LLM_API_KEY set in .env). "
                "Set KITCHENIQ_LLM_PROVIDER=gemini|openai and KITCHENIQ_LLM_API_KEY in .env to enable a live LLM."
            ),
        }

    provider = cfg["provider"]
    model = cfg["model"]
    api_key = os.environ.get("KITCHENIQ_LLM_API_KEY", "").strip()
    cache_key = (provider, model)
    now = time.monotonic()

    if not force_refresh and cache_key in _MODEL_CHECK_CACHE:
        ts, cached = _MODEL_CHECK_CACHE[cache_key]
        if now - ts < _CACHE_TTL_SECONDS:
            return {**cfg, **cached}

    try:
        if provider == "gemini":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}"
            resp = httpx.get(url, headers={"x-goog-api-key": api_key}, timeout=10.0)
        else:
            base = os.environ.get("KITCHENIQ_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            if base.endswith("/chat/completions"):
                base = base[: -len("/chat/completions")]
            url = f"{base}/models/{model}"
            resp = httpx.get(url, headers={"Authorization": f"Bearer {api_key}"}, timeout=10.0)

        if resp.status_code == 200:
            res = {
                "model_exists": True,
                "model_status_message": f"Model '{model}' verified available on {provider.capitalize()} API.",
            }
        elif resp.status_code in (404, 400):
            res = {
                "model_exists": False,
                "model_status_message": (
                    f"Configured model '{model}' was NOT found on {provider.capitalize()} API (HTTP {resp.status_code}). "
                    "Update KITCHENIQ_LLM_MODEL in .env (e.g. gemini-3.5-flash-lite or gpt-5.4-mini)."
                ),
            }
        elif resp.status_code in (401, 403):
            res = {
                "model_exists": False,
                "model_status_message": (
                    f"API key rejected by {provider.capitalize()} while checking model '{model}' (HTTP {resp.status_code}). "
                    "Check KITCHENIQ_LLM_API_KEY in .env."
                ),
            }
        else:
            res = {
                "model_exists": None,
                "model_status_message": f"Could not verify model '{model}' (HTTP {resp.status_code}). Assistant will fall back safely on error.",
            }
    except Exception as exc:
        res = {
            "model_exists": None,
            "model_status_message": f"Network error checking model '{model}': {type(exc).__name__}. Falling back to offline mock if unavailable.",
        }

    _MODEL_CHECK_CACHE[cache_key] = (now, res)
    return {**cfg, **res}


def _to_gemini_decls(declarations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for d in declarations:
        params = d.get("parameters", {"type": "object", "properties": {}})
        props = {
            k: {**v, "type": str(v.get("type", "string")).upper()}
            for k, v in params.get("properties", {}).items()
        }
        out.append({
            "name": d["name"],
            "description": d["description"],
            "parameters": {
                "type": "OBJECT",
                "properties": props,
                "required": params.get("required", []),
            },
        })
    return out


def call_llm_turn(
    *,
    provider: str,
    model: str,
    system_prompt: str,
    messages: list[dict[str, Any]],
    declarations: list[dict[str, Any]],
    api_key: str | None = None,
) -> dict[str, Any]:
    """Single tool-calling step returning ``{'text': str, 'tool_calls': [{'id', 'name', 'args'}]}``."""
    key = (api_key if api_key is not None else os.environ.get("KITCHENIQ_LLM_API_KEY", "")).strip()
    if provider == "gemini":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        contents = []
        for m in messages:
            role = m["role"]
            if role == "tool":
                contents.append({
                    "role": "user",
                    "parts": [{
                        "functionResponse": {
                            "name": m["name"],
                            "response": {"result": m["content"]},
                        }
                    }],
                })
            elif role == "assistant" and m.get("tool_calls"):
                if m.get("raw_parts"):
                    # Replay Gemini's exact model parts verbatim (preserves thoughtSignature & any extra fields)
                    contents.append({"role": "model", "parts": copy.deepcopy(m["raw_parts"])})
                else:
                    contents.append({
                        "role": "model",
                        "parts": [
                            {"functionCall": {"name": tc["name"], "args": tc.get("args", {})}}
                            for tc in m["tool_calls"]
                        ],
                    })
            else:
                g_role = "model" if role == "assistant" else "user"
                contents.append({"role": g_role, "parts": [{"text": str(m.get("content", ""))}]})

        resp = _post_with_retry(
            url,
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json_body={
                "system_instruction": {"parts": [{"text": system_prompt}]},
                "contents": contents,
                "tools": [{"functionDeclarations": _to_gemini_decls(declarations)}],
                "generationConfig": {"temperature": 0.1, "maxOutputTokens": 1500},
            },
            timeout=20.0,
        )
        data = resp.json()
        cand0 = (data.get("candidates") or [{}])[0] or {}
        finish_reason = cand0.get("finishReason")
        parts = (cand0.get("content") or {}).get("parts", [])
        text_parts = []
        tcs = []
        for idx, p in enumerate(parts):
            if "text" in p:
                text_parts.append(str(p["text"]))
            elif "functionCall" in p:
                fc = p["functionCall"]
                tcs.append({"id": f"call_{idx}", "name": str(fc["name"]), "args": dict(fc.get("args") or {})})
        return {
            "text": "\n".join(text_parts).strip(),
            "tool_calls": tcs,
            "raw_parts": copy.deepcopy(parts),
            "finish_reason": str(finish_reason) if finish_reason is not None else None,
        }

    if provider == "openai":
        url = os.environ.get("KITCHENIQ_LLM_BASE_URL", "https://api.openai.com/v1/chat/completions").strip()
        oai_msgs: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for m in messages:
            if m["role"] == "tool":
                oai_msgs.append({
                    "role": "tool",
                    "tool_call_id": m.get("tool_call_id", "call_0"),
                    "content": str(m["content"]),
                })
            elif m["role"] == "assistant" and m.get("tool_calls"):
                import json as _j
                oai_msgs.append({
                    "role": "assistant",
                    "content": m.get("content") or "",
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": _j.dumps(tc.get("args", {}))},
                        }
                        for tc in m["tool_calls"]
                    ],
                })
            else:
                oai_msgs.append({"role": m["role"], "content": str(m.get("content", ""))})

        oai_tools = [{"type": "function", "function": d} for d in declarations]
        resp = _post_with_retry(
            url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json_body={
                "model": model,
                "temperature": 0.1,
                "max_tokens": 1500,
                "messages": oai_msgs,
                "tools": oai_tools,
            },
            timeout=20.0,
        )
        data = resp.json()
        choice0 = data["choices"][0]
        finish_reason = choice0.get("finish_reason")
        msg = choice0["message"]
        tcs = []
        import json as _j
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            raw_args = fn.get("arguments") or "{}"
            parsed_args = _j.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            tcs.append({"id": str(tc.get("id", "call_0")), "name": str(fn["name"]), "args": parsed_args})
        return {
            "text": str(msg.get("content") or "").strip(),
            "tool_calls": tcs,
            "finish_reason": str(finish_reason) if finish_reason is not None else None,
        }

    raise ValueError(f"Unsupported LLM provider: {provider}")
