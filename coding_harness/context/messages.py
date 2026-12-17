"""Message-protocol helpers (ported from harness_next_mem/runtime/messages.py).

The OpenAI message protocol is where silent corruption happens: a tool call
without an id, a ``content=None`` reply, or two consecutive user turns will all
be rejected by SOME provider and accepted by others. These helpers normalise
once, in one place.
"""

from __future__ import annotations

import json
from typing import Any

#: Marker used by the graph's ``messages`` reducer to REPLACE the channel.
#: Appending cannot express context compression: the compressed history must
#: supersede the old one, otherwise every checkpoint grows forever.
REPLACE_KEY = "__replace__"


def replace_messages(messages: list[dict]) -> dict:
    """Reducer payload that replaces instead of appending."""
    return {REPLACE_KEY: list(messages or [])}


def nudge(messages: list[dict], text: str) -> None:
    """Append a guard message without leaving two consecutive user turns."""
    if messages and messages[-1].get("role") == "user":
        messages[-1]["content"] = f"{messages[-1]['content']}\n\n{text}"
    else:
        messages.append({"role": "user", "content": text})


def assistant_message(text: str, tool_calls: list[dict]) -> dict:
    """content is None when there was no thought."""
    msg: dict[str, Any] = {"role": "assistant", "content": text or None}
    if tool_calls:
        msg["tool_calls"] = [{
            "id": str(c.get("id") or f"call_{i}"),
            "type": "function",
            "function": {"name": str(c.get("name") or "unknown"),
                         "arguments": str(c.get("_raw") or json.dumps(
                             c.get("args") or {}, ensure_ascii=False))},
        } for i, c in enumerate(tool_calls)]
    return msg


def normalize_response(resp: dict | None) -> dict:
    """Coerce a sparse provider reply into the shape the graph relies on."""
    out = dict(resp or {})
    if not isinstance(out.get("tool_calls"), list):
        out["tool_calls"] = []
    if not isinstance(out.get("usage"), dict):
        out["usage"] = {}
    out["text"] = str(out.get("text") or "")
    valid: list[dict] = []
    for call in out["tool_calls"]:
        if not isinstance(call, dict):
            continue
        call.setdefault("name", "unknown")
        call.setdefault("id", None)
        call.setdefault("args", {})
        if not isinstance(call["args"], dict):
            call["args"] = {"_raw": str(call["args"])}
        valid.append(call)
    out["tool_calls"] = valid
    return out


def is_malformed(call: dict) -> bool:
    """A provider returned arguments that were not JSON: report, not run."""
    args = call.get("args")
    return isinstance(args, dict) and set(args) == {"_raw"}


def compress_context(messages: list[dict], budget: int = 140_000) -> int:
    """Shrink old outputs AND old tool arguments; return chars saved.

    The most recent 16 messages are kept intact: that is the working set the
    model is still reasoning about.
    """
    if budget <= 0:
        return 0
    total = sum(len(json.dumps(m, ensure_ascii=False, default=str)) for m in messages)
    if total <= budget:
        return 0
    cutoff = max(0, len(messages) - 16)
    saved = 0
    for m in messages[:cutoff]:
        if m.get("role") == "tool":
            content = str(m.get("content") or "")
            if len(content) > 400:
                saved += len(content) - 200
                m["content"] = content[:200] + f"\n...[compressed, was {len(content)} chars]"
        for call in m.get("tool_calls") or []:
            fn = call.get("function") or {}
            raw = str(fn.get("arguments") or "")
            if len(raw) > 400:
                saved += len(raw)
                fn["arguments"] = json.dumps({
                    "_compressed": f"old tool arguments ({len(raw)} chars) omitted"})
    return saved


def estimate_chars(messages: list[dict]) -> int:
    return sum(len(json.dumps(m, ensure_ascii=False, default=str)) for m in messages)


def truncate_balanced(text: str, limit: int = 12_000) -> str:
    """40% head / 60% tail: errors live at the tail of command output."""
    if len(text) <= limit:
        return text
    head = int(limit * 0.4)
    tail = limit - head
    omitted = len(text) - limit
    return text[:head] + f"\n...[{omitted} chars omitted]...\n" + text[-tail:]


BUDGET_WARNING_3 = ("Budget warning: 3 steps left. Write ALL required deliverable files "
                    "NOW (best effort), verify they exist, then call finish.")
BUDGET_WARNING_1 = ("FINAL step: if any deliverable is missing, write it NOW with your "
                    "best attempt, then call finish. No new exploration.")
EMPTY_RETRY_NUDGE = (
    "Your previous reply contained NO tool call: the output budget was "
    "consumed by internal reasoning (finish_reason=length). Do NOT "
    "reason at length. Reply with ONE short THOUGHT sentence and a tool "
    "call IMMEDIATELY. If every deliverable is already verified, call "
    "finish(result='done', summary=...). Keep the text very short so "
    "the tool call fits in the output budget.")
PROSE_NUDGE = (
    "A prose reply is not completion. Continue the ReAct loop yourself: "
    "state a THOUGHT and take the next ACTION with a tool call. If the "
    "assigned task is verified, call finish(result='done', summary=...); "
    "otherwise keep working.")

__all__ = [
    "REPLACE_KEY", "replace_messages", "nudge", "assistant_message",
    "normalize_response", "is_malformed", "compress_context", "estimate_chars",
    "truncate_balanced", "BUDGET_WARNING_3", "BUDGET_WARNING_1",
    "EMPTY_RETRY_NUDGE", "PROSE_NUDGE",
]