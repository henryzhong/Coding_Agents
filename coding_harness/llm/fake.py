"""Deterministic LLM stand-in for offline runs and tests.

``responses`` is a queue of normalized reply dicts; ``handler`` (optional)
computes a reply from (messages, tools, call_index). When both are exhausted
the model calls ``finish`` so loops terminate instead of spinning.
"""

from __future__ import annotations

from ..context.messages import normalize_response


class FakeLLM:
    def __init__(self, responses: list[dict] | None = None, handler=None):
        self.responses = list(responses or [])
        self.handler = handler
        self.calls: list[dict] = []
        self.primary_model = "fake-primary"
        self.fallback_model = "fake-fallback"

    def chat(self, messages: list[dict], *, tools: list[dict] | None = None,
             model: str | None = None, max_tokens: int | None = None,
             timeout: float | None = None, thinking: str | None = None) -> dict:
        idx = len(self.calls)
        self.calls.append({"messages": list(messages), "model": model,
                           "tools": tools, "thinking": thinking})
        if self.handler is not None:
            out = self.handler(messages, tools, idx)
            if out is not None:
                return normalize_response(out)
        if idx < len(self.responses):
            return normalize_response(self.responses[idx])
        return normalize_response({
            "text": "offline default: finishing",
            "tool_calls": [{"id": f"call_{idx}", "name": "finish",
                            "args": {"result": "done",
                                     "summary": "fake LLM default finish"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            "finish_reason": "tool_calls",
        })


def tool_reply(name: str, args: dict, text: str = "") -> dict:
    """Convenience builder for a scripted single tool call reply."""
    return {"text": text,
            "tool_calls": [{"id": f"call_{name}", "name": name, "args": args}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            "finish_reason": "tool_calls"}