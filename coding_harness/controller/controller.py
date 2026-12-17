"""Execution controller: the post-step fork with two branches.

    tool call ──> policy engine (pre-check) ──> tool runtime
    tool result ──┬─> update state  ──> state manager ──> checkpoint manager
                  └─> policy engine (post-check: artifact secret scan, audit)

The controller never executes tools itself; it gates them and records what
happened. ``update_state`` is the only write path into the state manager for
engine progress, and every state update is followed by a checkpoint append so
a crash always leaves a recoverable prefix.
"""

from __future__ import annotations

import logging
from pathlib import Path

from ..state.manager import StateManager
from .policy import Decision, PolicyContext, PolicyEngine

log = logging.getLogger("coding_harness.controller")


class ExecutionController:
    def __init__(self, state_manager: StateManager,
                 policy_engine: PolicyEngine | None = None,
                 checkpoint_manager=None):
        self.state = state_manager
        self.policy = policy_engine or PolicyEngine()
        self.checkpoints = checkpoint_manager

    # ------------------------------------------------------- policy branch
    def pre_tool(self, tool_name: str, args: dict, ctx: PolicyContext) -> Decision:
        decision = self.policy.check(tool_name, args, ctx)
        self.state.record_event(
            "policy_decision", phase="pre", tool=tool_name,
            action=decision.action, rule=decision.rule, reason=decision.reason,
            args_keys=sorted(args.keys()))
        return decision

    def post_tool(self, tool_name: str, result_text: str, task_id: str = "") -> None:
        self.state.record_event("tool_result", tool=tool_name,
                                task_id=task_id, chars=len(result_text or ""),
                                preview=(result_text or "")[:300])

    # -------------------------------------------------- update-state branch
    def update_state(self, node: str, state: dict) -> None:
        """Persist engine progress: state manager first, checkpoint second."""
        self.state.update({
            "last_node": node,
            "step": state.get("step", 0),
            "tokens_in": state.get("tokens_in", 0),
            "tokens_out": state.get("tokens_out", 0),
            "policy_denials": state.get("policy_denials", 0),
        })
        if self.checkpoints is not None:
            self.checkpoints.append(node, state)

    def register_artifact(self, path: str | Path, kind: str,
                          task_id: str = "") -> dict:
        """Artifact registration goes through the post-check policy branch."""
        p = Path(path)
        decision = Decision("allow", "default")
        if p.exists() and p.stat().st_size < 2_000_000:
            try:
                decision = self.policy.scan_artifact(p.read_text(encoding="utf-8"))
            except UnicodeDecodeError:
                pass                      # binary artifact: nothing to scan
        entry = self.state.register_artifact(p, kind, task_id)
        if not decision.allowed:
            entry["review"] = decision.action
            entry["review_rule"] = decision.rule
            self.state.record_event("policy_decision", phase="artifact",
                                    path=str(p), action=decision.action,
                                    rule=decision.rule, reason=decision.reason)
        return entry