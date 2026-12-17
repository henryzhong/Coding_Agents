"""Deterministic offline driver: walks the canonical skill sequences.

Used when CODING_HARNESS_LLM=fake so the FULL pipeline (planner -> scheduler
-> subagent -> engine -> tools -> controller -> state -> checkpoint) runs
end-to-end without network. It is a test/demo driver, not a model: it issues
the skill tool calls in order, stops on ERROR/DENIED/failed verification, and
finishes with a truthful summary.
"""

from __future__ import annotations

import json

from .fake import tool_reply

ANSIBLE_SEQ = ["skill_ansible_generate", "skill_ansible_validate",
               "skill_ansible_publish"]
VULN_SEQ = ["skill_vuln_scan", "skill_vuln_fix", "skill_vuln_publish"]


def _called_tools(messages: list[dict]) -> list[str]:
    names = []
    for m in messages:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                names.append((tc.get("function") or {}).get("name", ""))
    return names


def _last_tool_content(messages: list[dict]) -> str:
    for m in reversed(messages):
        if m.get("role") == "tool":
            return str(m.get("content") or "")
    return ""


def _detect_seq(messages: list[dict]) -> list[str]:
    # Detect from the task assignment first: the system prompt may contain
    # injected memory about OTHER skills, which must not steer this task.
    texts = []
    for m in messages:
        if m.get("role") == "user":
            texts.append(str(m.get("content") or ""))
            break
    if messages and messages[0].get("role") == "system":
        texts.append(str(messages[0].get("content") or ""))
    for text in texts:
        if "skill_ansible_generate" in text:
            return ANSIBLE_SEQ
        if "skill_vuln_scan" in text:
            return VULN_SEQ
    return []


def offline_script_handler(messages: list[dict], tools, idx: int):
    seq = _detect_seq(messages)
    called = _called_tools(messages)
    last = _last_tool_content(messages)
    if last.startswith(("ERROR", "DENIED")) or '"passed": false' in last \
            or '"published": false' in last:
        return tool_reply("finish", {"result": "failed",
                                     "summary": last[:500]}, text="stop on failure")
    for step in seq:
        if step not in called:
            return tool_reply(step, {}, text=f"offline step: {step}")
    return tool_reply("finish", {
        "result": "done",
        "summary": "offline script completed: " + ", ".join(called or ["(no tools)"]),
    }, text="done")