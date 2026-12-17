"""Step-level graph state (ported from harness_next_mem/graph/robust_state.py).

Checkpoints once per ReAct step. Reducers matter: several nodes append to the
same channel in one superstep; without ``Annotated[..., append]`` a node
returning ``messages`` would silently overwrite another node's write.

``messages`` additionally accepts a REPLACE payload because context
compression must supersede the old history instead of growing it.

Live objects (LLM client, tool runtime, controller) are deliberately absent:
they stay in ``configurable`` so the checkpoint payload remains serializable.
"""

from __future__ import annotations

import time
from typing import Annotated, Any, TypedDict

from ..context.messages import REPLACE_KEY


def append_reducer(left: list | None, right: list | None) -> list:
    """LangGraph reducer: concatenate channel writes instead of replacing."""
    if right is None:
        return list(left or [])
    if left is None:
        return list(right)
    return list(left) + list(right)


def messages_reducer(left: list | None, right: Any) -> list:
    """Append, unless the node asked for a replacement (context compression)."""
    if isinstance(right, dict) and REPLACE_KEY in right:
        return list(right.get(REPLACE_KEY) or [])
    if right is None:
        return list(left or [])
    if not isinstance(right, list):
        right = [right]
    return list(left or []) + list(right)


def initial_step_state(*, run_name: str, task_id: str, instruction: str,
                       logs_dir: str, trial_timeout: float,
                       max_steps: int = 40, system: str = "",
                       step_max_tokens: int = 16384) -> "StepState":
    return {
        "run_name": run_name,
        "task_id": task_id,
        "instruction": instruction,
        "logs_dir": logs_dir,
        "system": system,
        "messages": [],
        "trace": [],
        "signals": [],
        "step": 0,
        "max_steps": int(max_steps),
        "deadline_monotonic": time.monotonic() + float(trial_timeout),
        "deadline_wall": time.time() + float(trial_timeout),
        "started_at": time.time(),
        "active_model": "",
        "switches": 0,
        "consecutive_llm_errors": 0,
        "empty_generations": 0,
        "prose_replies": 0,
        "recoveries": 0,
        "tool_calls": [],
        "tool_results": [],
        "last_response": {},
        "outcome": {},
        "terminal": False,
        "pending_finish": False,
        "next_action": "",
        "finish_reason": "",
        "failure_class": "",
        "checkpoint_seq": 0,
        "tokens_in": 0,
        "tokens_out": 0,
        "step_max_tokens": int(step_max_tokens),
        "transport_degraded": False,
        "llm_error_total": 0,
        "policy_denials": 0,
    }


class StepState(TypedDict, total=False):
    run_name: str
    task_id: str
    instruction: str
    logs_dir: str
    system: str
    messages: Annotated[list[dict], messages_reducer]
    trace: Annotated[list[dict], append_reducer]
    signals: Annotated[list[dict], append_reducer]
    step: int
    max_steps: int
    deadline_monotonic: float
    deadline_wall: float
    started_at: float
    active_model: str
    switches: int
    consecutive_llm_errors: int
    empty_generations: int
    prose_replies: int
    recoveries: int
    tool_calls: list[dict]
    tool_results: list[dict]
    last_response: dict
    outcome: dict
    terminal: bool
    pending_finish: bool
    next_action: str
    finish_reason: str
    failure_class: str
    checkpoint_seq: int
    tokens_in: int
    tokens_out: int
    step_max_tokens: int
    transport_degraded: bool
    llm_error_total: int
    policy_denials: int


APPEND_CHANNELS = ("trace", "signals")
REPLACE_CHANNELS = ("messages",)


def merge_step_state(base: dict, patch: dict | None) -> dict:
    """Apply a node's partial update with the same reducers as LangGraph."""
    out = dict(base or {})
    for key, value in (patch or {}).items():
        if key in REPLACE_CHANNELS:
            out[key] = messages_reducer(out.get(key), value)
        elif key in APPEND_CHANNELS:
            out[key] = append_reducer(out.get(key), value)
        else:
            out[key] = value
    return out


def deadline_hit(state: dict) -> bool:
    return time.monotonic() >= float(state.get("deadline_monotonic", float("inf")))


def step_cap_hit(state: dict) -> bool:
    return int(state.get("step", 0)) >= int(state.get("max_steps", 40))


def serializable(state: dict) -> dict:
    """Checkpoint-safe copy (drop anything that snuck in from configurable)."""
    return {k: v for k, v in state.items()
            if k not in {"runtime", "config"} and not k.startswith("_")}


def rehydrate(state: dict) -> dict:
    """Fix wall-clock fields after loading a checkpoint in a NEW process.

    ``time.monotonic()`` is not portable across processes. We persist
    ``deadline_wall`` (epoch seconds) and rebuild the monotonic value from the
    remaining real time on resume.
    """
    out = dict(state or {})
    wall = out.get("deadline_wall")
    if wall:
        out["deadline_monotonic"] = time.monotonic() + max(
            0.0, float(wall) - time.time())
    return out