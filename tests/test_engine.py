"""Step-machine semantics: routing, guards, failure classes, checkpoints."""

from __future__ import annotations

from coding_harness.engine.workflow import run_graph
from coding_harness.llm.fake import FakeLLM, tool_reply


def test_done_loop(engine_env):
    llm = FakeLLM(responses=[
        tool_reply("bash", {"command": "echo ok"}),
        tool_reply("finish", {"result": "done", "summary": "all good"}),
    ])
    graph, state, runtime, state_mgr, ckpt = engine_env(llm)
    final = run_graph(graph, state, "r-t", runtime)
    assert final["outcome"]["result"] == "done"
    assert final["outcome"]["summary"] == "all good"
    assert final["terminal"]
    assert ckpt.step_log.latest("r-t")["terminal"]
    types = {e["type"] for e in state_mgr.events()}
    assert {"start", "llm_call", "tool_result", "final"} <= types


def test_destructive_command_denied_but_loop_continues(engine_env):
    llm = FakeLLM(responses=[
        tool_reply("bash", {"command": "rm -rf /"}),
        tool_reply("finish", {"result": "done", "summary": "recovered"}),
    ])
    graph, state, runtime, state_mgr, ckpt = engine_env(llm)
    final = run_graph(graph, state, "r-t", runtime)
    assert final["outcome"]["result"] == "done"
    assert final["policy_denials"] == 1
    tool_msgs = [m for m in final["messages"] if m.get("role") == "tool"]
    assert any("DENIED [destructive_command]" in m["content"] for m in tool_msgs)
    decisions = [e for e in state_mgr.events() if e["type"] == "policy_decision"]
    assert any(d["rule"] == "destructive_command" for d in decisions)


def test_prose_exhaustion_is_protocol_failure(engine_env):
    llm = FakeLLM(responses=[{"text": "just prose"}] * 5)
    graph, state, runtime, *_ = engine_env(llm)
    final = run_graph(graph, state, "r-t", runtime)
    assert final["outcome"]["result"] == "failed"
    assert final["failure_class"] == "protocol"


def test_empty_generation_exhaustion_is_protocol_failure(engine_env):
    llm = FakeLLM(responses=[{"text": ""}] * 5)
    graph, state, runtime, *_ = engine_env(llm)
    final = run_graph(graph, state, "r-t", runtime)
    assert final["failure_class"] == "protocol"


def test_transport_errors_switch_model_then_finalize_infra(engine_env):
    err = {"error": {"class": "transport", "message": "read timeout"}}
    llm = FakeLLM(responses=[err] * 12)
    graph, state, runtime, state_mgr, _ = engine_env(llm)
    final = run_graph(graph, state, "r-t", runtime)
    assert final["failure_class"] == "infra"
    assert final["switches"] >= 1
    assert any(c.get("model") == runtime.settings.fallback_model
               for c in llm.calls if c.get("model"))


def test_fatal_4xx_is_config_failure(engine_env):
    llm = FakeLLM(responses=[{"error": {"class": "fatal", "message": "HTTP 401"}}])
    graph, state, runtime, *_ = engine_env(llm)
    final = run_graph(graph, state, "r-t", runtime)
    assert final["failure_class"] == "config"


def test_step_cap_finalizes(engine_env):
    llm = FakeLLM(responses=[tool_reply("bash", {"command": f"echo {i}"})
                             for i in range(10)])
    graph, state, runtime, *_ = engine_env(llm)
    state["max_steps"] = 3
    final = run_graph(graph, state, "r-t", runtime)
    assert final["failure_class"] == "step_cap"
    assert final["outcome"]["steps"] == 3


def test_checkpoint_resume_continues(engine_env):
    llm = FakeLLM(responses=[
        tool_reply("bash", {"command": "echo step1"}),
        tool_reply("finish", {"result": "done", "summary": "resumed run"}),
    ])
    graph, state, runtime, state_mgr, ckpt = engine_env(llm)
    final = run_graph(graph, state, "r-t", runtime)
    assert final["outcome"]["result"] == "done"
    # a fresh CheckpointManager (new "process") sees the terminal state and
    # refuses to resume finished work
    from coding_harness.checkpoint import CheckpointManager
    reborn = CheckpointManager(runtime.settings, "r-t")
    assert reborn.resume_state() is None
    assert len(reborn.history()) >= 2