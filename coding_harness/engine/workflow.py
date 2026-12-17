"""LangGraph assembly: the step state machine.

    START -> prepare -> call_model -[route_model]-+-> run_tools -> observe -+
                  ^                               |-> recover  -[route]----+ |
                  |                               |-> nudge ---------------+ |
                  |                               +-> finalize -> END       |
                  +------------------------- call_model <-------------------+

RetryPolicy hangs ONLY on run_tools (idempotent-tool transient failures).
LLM errors deliberately do NOT use RetryPolicy: they become signals routed
through recover -> model switch, because switching beats blindly retrying a
timing-out model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from . import nodes
from .state import StepState


@dataclass
class EngineRuntime:
    """Live objects travel in ``configurable``, never in checkpointed State."""
    settings: Any
    llm: Any
    tools: Any
    controller: Any
    context: Any
    memory: Any = None
    state: Any = None                     # StateManager
    project: Any = None                   # ProjectProfile
    allowed_tools: list[str] = field(default_factory=list)
    template_whitelist: list[str] = field(default_factory=list)


def build_graph(runtime: EngineRuntime, checkpointer=None):
    graph = StateGraph(StepState)
    graph.add_node("prepare", nodes.prepare)
    graph.add_node("call_model", nodes.call_model)
    graph.add_node("run_tools", nodes.run_tools,
                   retry_policy=RetryPolicy(
                       max_attempts=runtime.settings.tool_retry_max_attempts))
    graph.add_node("observe", nodes.observe)
    graph.add_node("recover", nodes.recover)
    graph.add_node("nudge", nodes.nudge_node)
    graph.add_node("finalize", nodes.finalize)

    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "call_model")
    graph.add_conditional_edges("call_model", nodes.route_model, {
        "tools": "run_tools", "recover": "recover",
        "nudge": "nudge", "finalize": "finalize",
    })
    graph.add_edge("run_tools", "observe")
    graph.add_conditional_edges("observe", nodes.route_step, {
        "call_model": "call_model", "finalize": "finalize",
    })
    graph.add_conditional_edges("recover", nodes.route_after_recover, {
        "call_model": "call_model", "finalize": "finalize",
    })
    graph.add_edge("nudge", "call_model")
    graph.add_edge("finalize", END)

    try:
        return graph.compile(checkpointer=checkpointer, durability="sync")
    except TypeError:                     # older langgraph without durability kw
        return graph.compile(checkpointer=checkpointer)


def run_graph(compiled, state: dict, thread_id: str, runtime: EngineRuntime,
              recursion_limit: int = 240) -> dict:
    config = {"configurable": {"thread_id": thread_id, "runtime": runtime},
              "recursion_limit": recursion_limit}
    return compiled.invoke(state, config)