"""Step-graph nodes (semantics ported from harness_next_mem/graph/step_nodes.py).

All nodes are SYNC functions: LangGraph injects ``config`` and the live
runtime travels in ``configurable`` (never in State, so checkpoints stay
serializable). Routing reads ``next_action`` — ``signals`` is an append-only
audit channel and must never be used for routing (step N's signal is still
"last" at step N+1).

IMPORTANT: do NOT add ``from __future__ import annotations`` here. LangGraph
decides whether to inject ``config`` by comparing annotation OBJECTS; deferred
string annotations silently disable config injection (a bug proven by the
harness_next verify suite).
"""

import json
import logging
import time
from pathlib import Path

from langchain_core.runnables import RunnableConfig

from ..context.messages import (
    BUDGET_WARNING_1, BUDGET_WARNING_3, EMPTY_RETRY_NUDGE, PROSE_NUDGE,
    assistant_message, compress_context, estimate_chars, is_malformed,
    nudge, replace_messages,
)
from ..controller.policy import PolicyContext
from .state import deadline_hit, step_cap_hit

log = logging.getLogger("coding_harness.engine")


def _rt(config):
    return (config or {}).get("configurable", {}).get("runtime")


def _policy_ctx(rt, state) -> PolicyContext:
    pr_history = []
    if rt.state is not None:
        for ev in rt.state.events():
            if ev.get("type") == "pr_created":
                pr_history.append({"repo": ev.get("repo"), "at": ev.get("t", 0)})
    return PolicyContext(
        workdir=rt.tools.workdir,
        allowed_tools=set(rt.allowed_tools),
        protected_branches=tuple(rt.project.protected_branches) if rt.project else ("main", "master"),
        template_whitelist=set(rt.template_whitelist),
        pr_history=pr_history,
        pr_rate_limit_per_hour=rt.settings.pr_rate_limit_per_hour)


# --------------------------------------------------------------------- prepare
def prepare(state: dict, config: RunnableConfig) -> dict:
    rt = _rt(config)
    patch = {
        "active_model": rt.settings.primary_model,
        "checkpoint_seq": int(state.get("checkpoint_seq", 0)) + 1,
        "trace": [{"node": "prepare", "at": time.time()}],
    }
    if not state.get("messages"):
        assignment = rt.context.build_assignment(state)
        patch["messages"] = [{"role": "user", "content": assignment}]
    if rt.state is not None:
        rt.state.record_event("step", node="prepare", task_id=state.get("task_id"))
    return patch


# ------------------------------------------------------------------ call_model
def call_model(state: dict, config: RunnableConfig) -> dict:
    rt = _rt(config)
    messages = list(state.get("messages") or [])
    remaining = int(state.get("max_steps", 40)) - int(state.get("step", 0))
    if remaining == 3:
        nudge(messages, BUDGET_WARNING_3)
    elif remaining == 1:
        nudge(messages, BUDGET_WARNING_1)

    timeout = rt.settings.llm_timeout
    if state.get("transport_degraded"):
        timeout = rt.settings.llm_timeout_after_error
    resp = rt.llm.chat(
        [{"role": "system", "content": state.get("system", "")}] + messages,
        tools=rt.tools.schemas(set(rt.allowed_tools)),
        model=state.get("active_model") or None,
        max_tokens=state.get("step_max_tokens"),
        timeout=timeout)

    usage = resp.get("usage") or {}
    patch = {
        "last_response": resp,
        "tokens_in": int(state.get("tokens_in", 0)) + int(usage.get("prompt_tokens", 0)),
        "tokens_out": int(state.get("tokens_out", 0)) + int(usage.get("completion_tokens", 0)),
        "checkpoint_seq": int(state.get("checkpoint_seq", 0)) + 1,
    }

    err = resp.get("error")
    if err:
        streak = int(state.get("consecutive_llm_errors", 0)) + 1
        total = int(state.get("llm_error_total", 0)) + 1
        patch.update({"consecutive_llm_errors": streak, "llm_error_total": total,
                      "signals": [{"kind": "llm_error", "class": err.get("class"),
                                   "message": str(err.get("message"))[:200],
                                   "step": state.get("step", 0)}]})
        if err.get("class") == "fatal":
            patch.update({"next_action": "finalize", "failure_class": "config",
                          "finish_reason": str(err.get("message"))[:300]})
        else:
            patch["next_action"] = "recover"
        return patch

    patch["consecutive_llm_errors"] = 0
    calls = resp.get("tool_calls") or []
    text = resp.get("text") or ""

    if not calls:
        if not text.strip():
            empties = int(state.get("empty_generations", 0)) + 1
            patch["empty_generations"] = empties
            patch["signals"] = [{"kind": "empty_generation", "n": empties}]
            if empties <= rt.settings.empty_response_retries:
                patch["next_action"] = "nudge"
                patch["last_response"] = {**resp, "_nudge": "empty"}
            else:
                patch.update({"next_action": "finalize", "failure_class": "protocol",
                              "finish_reason": "empty generations exhausted"})
            return patch
        prose = int(state.get("prose_replies", 0)) + 1
        patch["prose_replies"] = prose
        patch["messages"] = [assistant_message(text, [])]
        if prose <= 2:
            patch["next_action"] = "nudge"
            patch["last_response"] = {**resp, "_nudge": "prose"}
        else:
            patch.update({"next_action": "finalize", "failure_class": "protocol",
                          "finish_reason": "prose replies exhausted"})
        return patch

    patch["prose_replies"] = 0
    patch["messages"] = [assistant_message(text, calls)]
    patch["tool_calls"] = calls
    patch["next_action"] = "tools"
    if any(c.get("name") == "finish" for c in calls):
        patch["pending_finish"] = True
    if rt.state is not None:
        rt.state.record_event("llm_call", task_id=state.get("task_id"),
                              model=state.get("active_model"),
                              tool_calls=[c.get("name") for c in calls],
                              tokens=usage)
    return patch


def route_model(state: dict) -> str:
    return state.get("next_action") or "finalize"


# ------------------------------------------------------------------- run_tools
def run_tools(state: dict, config: RunnableConfig) -> dict:
    rt = _rt(config)
    ctx = _policy_ctx(rt, state)
    results = []
    messages = []
    denials = int(state.get("policy_denials", 0))
    outcome = dict(state.get("outcome") or {})
    for call in state.get("tool_calls") or []:
        name = call.get("name") or "unknown"
        args = call.get("args") or {}
        call_id = str(call.get("id") or f"call_{len(results)}")
        if name == "finish":
            outcome = {"result": str(args.get("result") or "done"),
                       "summary": str(args.get("summary") or "")}
            results.append({"tool": name, "output": "FINISH"})
            messages.append({"role": "tool", "tool_call_id": call_id,
                             "content": "finish acknowledged"})
            continue
        if is_malformed(call):
            output = f"ERROR: malformed tool arguments (not JSON): {args.get('_raw', '')[:200]}"
        else:
            decision = rt.controller.pre_tool(name, args, ctx)
            if not decision.allowed:
                denials += 1
                output = f"DENIED [{decision.rule}]: {decision.reason}"
            else:
                output = rt.tools.dispatch(name, args)
                rt.controller.post_tool(name, output, state.get("task_id", ""))
        results.append({"tool": name, "output": output[:2000]})
        messages.append({"role": "tool", "tool_call_id": call_id, "content": output})
    return {
        "messages": messages,
        "tool_results": results,
        "tool_calls": [],
        "policy_denials": denials,
        "outcome": outcome,
        "next_action": "observe",
        "checkpoint_seq": int(state.get("checkpoint_seq", 0)) + 1,
        "trace": [{"node": "run_tools", "tools": [r["tool"] for r in results],
                   "at": time.time()}],
    }


# --------------------------------------------------------------------- observe
def observe(state: dict, config: RunnableConfig) -> dict:
    rt = _rt(config)
    step = int(state.get("step", 0)) + 1
    messages = list(state.get("messages") or [])
    saved = compress_context(messages, rt.settings.context_budget)
    patch = {
        "step": step,
        "checkpoint_seq": int(state.get("checkpoint_seq", 0)) + 1,
        "trace": [{"node": "observe", "step": step, "compressed_chars": saved,
                   "context_chars": estimate_chars(messages), "at": time.time()}],
    }
    if saved:
        patch["messages"] = replace_messages(messages)
        patch["signals"] = [{"kind": "context_compressed", "saved": saved}]

    if state.get("pending_finish"):
        patch["next_action"] = "finalize"
    elif deadline_hit(state):
        patch.update({"next_action": "finalize", "failure_class": "timeout",
                      "finish_reason": "wall-clock deadline reached"})
    elif step_cap_hit({**state, "step": step}):
        patch.update({"next_action": "finalize", "failure_class": "step_cap",
                      "finish_reason": "step budget exhausted"})
    else:
        patch["next_action"] = "call_model"

    merged = {**state, **patch}
    rt.controller.update_state("observe", merged)
    if rt.state is not None:
        rt.state.record_event("step", node="observe", step=step,
                              task_id=state.get("task_id"))
    return patch


def route_step(state: dict) -> str:
    return "finalize" if state.get("next_action") == "finalize" else "call_model"


# --------------------------------------------------------------------- recover
def recover(state: dict, config: RunnableConfig) -> dict:
    rt = _rt(config)
    recoveries = int(state.get("recoveries", 0)) + 1
    time.sleep(min(2 ** min(recoveries, 5), 30))
    patch = {
        "recoveries": recoveries,
        "transport_degraded": True,
        "checkpoint_seq": int(state.get("checkpoint_seq", 0)) + 1,
        "signals": [{"kind": "recover", "n": recoveries}],
        "trace": [{"node": "recover", "at": time.time()}],
    }
    streak = int(state.get("consecutive_llm_errors", 0))
    total = int(state.get("llm_error_total", 0))
    switches = int(state.get("switches", 0))
    if (streak >= rt.settings.fallback_error_threshold
            and switches < rt.settings.fallback_max_switches):
        patch.update({"active_model": rt.settings.fallback_model,
                      "switches": switches + 1, "consecutive_llm_errors": 0})
        if rt.memory is not None:
            rt.memory.log_adoption("model_switch", {
                "from": state.get("active_model"), "to": rt.settings.fallback_model,
                "reason": "llm_error_streak"})
        patch["next_action"] = "call_model"
    elif total >= rt.settings.llm_error_cap or streak >= rt.settings.llm_error_streak_cap:
        patch.update({"next_action": "finalize", "failure_class": "infra",
                      "finish_reason": "LLM error budget exhausted"})
    else:
        patch["next_action"] = "call_model"
    return patch


def route_after_recover(state: dict) -> str:
    return state.get("next_action") or "call_model"


# ----------------------------------------------------------------------- nudge
def nudge_node(state: dict, config: RunnableConfig) -> dict:
    rt = _rt(config)
    messages = list(state.get("messages") or [])
    kind = (state.get("last_response") or {}).get("_nudge", "prose")
    nudge(messages, EMPTY_RETRY_NUDGE if kind == "empty" else PROSE_NUDGE)
    step = int(state.get("step", 0)) + 1
    patch = {
        "messages": replace_messages(messages),
        "step": step,
        "next_action": "call_model",
        "checkpoint_seq": int(state.get("checkpoint_seq", 0)) + 1,
        "trace": [{"node": "nudge", "kind": kind, "at": time.time()}],
    }
    rt.controller.update_state("nudge", {**state, **patch})
    return patch


# -------------------------------------------------------------------- finalize
def finalize(state: dict, config: RunnableConfig) -> dict:
    rt = _rt(config)
    outcome = dict(state.get("outcome") or {})
    failure_class = state.get("failure_class") or ""
    if not outcome:
        outcome = {"result": "failed" if failure_class else "done",
                   "summary": state.get("finish_reason") or ""}
    if failure_class:
        outcome["result"] = "failed"
        outcome["failure_class"] = failure_class
    outcome.update({
        "steps": int(state.get("step", 0)),
        "tokens_in": int(state.get("tokens_in", 0)),
        "tokens_out": int(state.get("tokens_out", 0)),
        "duration_sec": round(time.time() - float(state.get("started_at", time.time())), 2),
        "policy_denials": int(state.get("policy_denials", 0)),
        "model_switches": int(state.get("switches", 0)),
    })
    logs_dir = Path(state.get("logs_dir") or rt.tools.workdir)
    logs_dir.mkdir(parents=True, exist_ok=True)
    final_path = logs_dir / "run-final.json"
    final_path.write_text(json.dumps(outcome, ensure_ascii=False, indent=2),
                          encoding="utf-8")
    if rt.state is not None:
        rt.controller.register_artifact(final_path, "run_final", state.get("task_id", ""))
        rt.state.task_status(state.get("task_id", ""),
                             "done" if outcome.get("result") == "done" else "failed",
                             outcome=outcome)
        rt.state.record_event("final", task_id=state.get("task_id"), outcome=outcome)
    if rt.memory is not None:
        rt.memory.record_episode(
            task_id=state.get("task_id", ""),
            summary=f"{state.get('instruction', '')[:300]}\noutcome: {outcome.get('summary', '')}",
            outcome=str(outcome.get("result")),
            project=rt.project.name if rt.project else "")
    patch = {
        "outcome": outcome,
        "terminal": True,
        "failure_class": failure_class or outcome.get("failure_class", ""),
        "next_action": "end",
        "checkpoint_seq": int(state.get("checkpoint_seq", 0)) + 1,
        "trace": [{"node": "finalize", "at": time.time()}],
    }
    rt.controller.update_state("finalize", {**state, **patch})
    return patch