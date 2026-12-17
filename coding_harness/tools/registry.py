"""Tool runtime: registry + dispatch + guards.

The runtime is the only place that touches the outside world on behalf of the
model. Guards that live here (repeat-command denial, timeout clamping,
balanced truncation) are behavioral; authorization lives in the policy engine
and is applied by the execution controller BEFORE dispatch.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..context.messages import truncate_balanced

log = logging.getLogger("coding_harness.tools")


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict                       # JSON schema (OpenAI function shape)
    fn: Callable[..., str]
    tags: tuple[str, ...] = ()

    def schema(self) -> dict:
        return {"name": self.name, "description": self.description,
                "parameters": self.parameters}


FINISH_SCHEMA = {
    "type": "object",
    "properties": {
        "result": {"type": "string", "enum": ["done", "failed"]},
        "summary": {"type": "string"},
    },
    "required": ["result", "summary"],
}


class ToolRuntime:
    def __init__(self, settings, workdir: str | Path, state_manager=None):
        self.settings = settings
        self.workdir = Path(workdir).resolve()
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.state = state_manager
        self.specs: dict[str, ToolSpec] = {}
        self._recent_cmds: list[str] = []
        self._denied_repeats = 0
        # Bound by the subagent runner; skill/github/memory tools read these.
        self.project = None
        self.github = None
        self.memory = None
        self.controller = None
        self.register(ToolSpec(
            "finish", "Declare the task complete (or failed) with a summary.",
            FINISH_SCHEMA, lambda args, rt: "FINISH", tags=("control",)))

    def register(self, spec: ToolSpec) -> None:
        self.specs[spec.name] = spec

    def schemas(self, allowed: set[str] | None = None) -> list[dict]:
        return [s.schema() for name, s in sorted(self.specs.items())
                if allowed is None or name in allowed]

    def has(self, name: str) -> bool:
        return name in self.specs

    def dispatch(self, name: str, args: dict) -> str:
        spec = self.specs.get(name)
        if spec is None:
            return f"ERROR: unknown tool {name!r}"
        try:
            out = spec.fn(args, self)
        except Exception as exc:  # noqa: BLE001 - tool errors are data, not crashes
            log.warning("tool %s failed: %s", name, exc)
            return f"ERROR: {type(exc).__name__}: {exc}"
        return truncate_balanced(str(out))

    # ------------------------------------------------------------- guards
    def repeat_guard(self, command: str) -> bool:
        """True when the same command ran 3 times consecutively (v1 parity)."""
        self._recent_cmds.append(command)
        self._recent_cmds = self._recent_cmds[-3:]
        if len(self._recent_cmds) == 3 and len(set(self._recent_cmds)) == 1:
            self._denied_repeats += 1
            return True
        return False