"""OpenAI-compatible chat client (DeepSeek by default, Ark legacy), sync httpx.

DeepSeek official contract (api-docs.deepseek.com):
* POST {base}/chat/completions, ``Authorization: Bearer <key>``;
* models: ``deepseek-flash`` (= DeepSeek-V4.1-Flash-1214), ``deepseek-v4-pro``;
  ``deepseek-chat``/``deepseek-reasoner`` were retired 2026-07-24;
* tools / tool_choice=auto supported (thinking mode forbids ``required``);
* thinking: ``{"type": "enabled"|"disabled"}`` (defaults to enabled when omitted).

The engine nodes are synchronous, so the transport is sync too. Error taxonomy
matches what the step graph routes on:

* ``transport``  – timeout / connection failure  → recover node (backoff)
* ``rate_limit`` – HTTP 429                      → recover node (longer backoff)
* ``fatal``      – other 4xx                     → finalize(failure_class=config)
* ``server``     – 5xx                           → recover node
"""

from __future__ import annotations

import json
import logging

import httpx

from ..context.messages import normalize_response

log = logging.getLogger("coding_harness.llm")


class OpenAICompatClient:
    def __init__(self, settings):
        self.settings = settings
        self.base_url = settings.llm_base_url
        self.api_key = settings.llm_api_key
        self.primary_model = settings.primary_model
        self.fallback_model = settings.fallback_model

    def chat(self, messages: list[dict], *, tools: list[dict] | None = None,
             model: str | None = None, max_tokens: int | None = None,
             timeout: float | None = None, thinking: str | None = None) -> dict:
        model = model or self.primary_model
        body: dict = {
            "model": model,
            "messages": messages,
            "max_tokens": int(max_tokens or self.settings.llm_max_tokens),
        }
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
            body["tool_choice"] = "auto"
        think = thinking if thinking is not None else self.settings.thinking
        if think in ("enabled", "disabled"):
            body["thinking"] = {"type": think}
        try:
            resp = httpx.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}",
                         "Content-Type": "application/json"},
                json=body,
                timeout=timeout or self.settings.llm_timeout,
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return normalize_response({"error": {
                "class": "transport", "message": f"{type(exc).__name__}: {exc}"}})
        if resp.status_code == 429:
            return normalize_response({"error": {
                "class": "rate_limit", "message": "HTTP 429 rate limited"}})
        if 400 <= resp.status_code < 500:
            return normalize_response({"error": {
                "class": "fatal",
                "message": f"HTTP {resp.status_code}: {resp.text[:500]}"}})
        if resp.status_code >= 500:
            return normalize_response({"error": {
                "class": "server", "message": f"HTTP {resp.status_code}"}})
        try:
            data = resp.json()
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            calls = []
            for i, tc in enumerate(msg.get("tool_calls") or []):
                fn = tc.get("function") or {}
                raw = fn.get("arguments") or "{}"
                try:
                    args = json.loads(raw)
                    if not isinstance(args, dict):
                        args = {"_raw": raw}
                except (json.JSONDecodeError, ValueError):
                    args = {"_raw": raw}
                calls.append({"id": tc.get("id") or f"call_{i}",
                              "name": fn.get("name") or "unknown",
                              "args": args})
            usage = data.get("usage") or {}
            return normalize_response({
                "text": msg.get("content") or "",
                "tool_calls": calls,
                "usage": {"prompt_tokens": usage.get("prompt_tokens", 0),
                          "completion_tokens": usage.get("completion_tokens", 0)},
                "finish_reason": choice.get("finish_reason") or "",
            })
        except (ValueError, KeyError, IndexError) as exc:
            return normalize_response({"error": {
                "class": "transport", "message": f"bad response shape: {exc}"}})


#: legacy alias (pre-DeepSeek name)
ArkClient = OpenAICompatClient