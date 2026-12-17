"""Subagent runner: assembles the full pipeline for ONE task.

    context manager -> execution engine -> tool runtime
         -> execution controller -> state manager -> checkpoint manager

The runner is the only place where live objects are wired together; everything
downstream receives them through ``configurable`` or constructor injection.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from ..checkpoint import CheckpointManager
from ..context.manager import ContextManager
from ..controller.controller import ExecutionController
from ..controller.policy import PolicyEngine
from ..engine.state import initial_step_state
from ..engine.workflow import EngineRuntime, build_graph, run_graph
from ..tools import build_default_runtime
from ..tools.github_tools import github_specs
from ..tools.memory_tools import memory_specs


class SubagentRunner:
    def __init__(self, settings, llm, github, memory, skills: dict, specs: dict):
        self.settings = settings
        self.llm = llm
        self.github = github
        self.memory = memory
        self.skills = skills
        self.specs = specs

    def run(self, task: dict, project, run_dir: str | Path, state_manager) -> dict:
        task_id = str(task.get("id") or "task")
        spec = self.specs.get(task.get("role") or "coder")
        if spec is None:
            raise ValueError(f"unknown subagent role {task.get('role')!r}")
        run_dir = Path(run_dir)
        if spec.name == "reviewer":
            # Read-only reviewer inspects ALL sibling task workdirs; its
            # tool grant has no write/bash, so the wider sandbox is safe.
            workdir = run_dir / "workdir"
            workdir.mkdir(parents=True, exist_ok=True)
        else:
            workdir = run_dir / "workdir" / task_id
            if project is not None and project.source_dir and not workdir.exists():
                src = Path(project.source_dir)
                if src.is_dir():
                    shutil.copytree(src, workdir,
                                    ignore=shutil.ignore_patterns(".git", ".venv",
                                                                  "__pycache__", "*.pyc"))
            workdir.mkdir(parents=True, exist_ok=True)

        tools = build_default_runtime(self.settings, workdir, state_manager)
        for spec_tool in github_specs() + memory_specs():
            tools.register(spec_tool)
        whitelist: set[str] = set()
        for skill_name in spec.skills:
            skill = self.skills.get(skill_name)
            if skill is None:
                continue
            for tool_spec in skill.tools():
                tools.register(tool_spec)
            whitelist |= skill.template_whitelist()
        run_name = run_dir.name
        thread_id = f"{run_name}-{task_id}"
        checkpoints = CheckpointManager(self.settings, thread_id)
        controller = ExecutionController(state_manager, PolicyEngine(self.settings),
                                         checkpoints)
        tools.project = project
        tools.github = self.github
        tools.memory = self.memory
        tools.controller = controller
        context = ContextManager(self.settings, self.memory, project, spec, self.skills)

        state = initial_step_state(
            run_name=run_name, task_id=task_id,
            instruction=str(task.get("instruction") or ""),
            logs_dir=str(run_dir / "logs" / task_id),
            trial_timeout=float(task.get("timeout_sec") or self.settings.task_timeout_sec),
            max_steps=int(task.get("max_steps") or self.settings.max_steps),
            step_max_tokens=self.settings.llm_max_tokens)
        state["workdir"] = str(workdir)
        state["deliverables"] = list(task.get("deliverables") or [])
        state["system"] = context.build_system(state)

        runtime = EngineRuntime(
            settings=self.settings, llm=self.llm, tools=tools,
            controller=controller, context=context, memory=self.memory,
            state=state_manager, project=project,
            allowed_tools=list(spec.allowed_tools),
            template_whitelist=sorted(whitelist))

        resumed = checkpoints.resume_state()
        if resumed is not None:
            resumed["system"] = state["system"]
            resumed["workdir"] = str(workdir)
            state = resumed
            state_manager.record_event("resume", task_id=task_id,
                                       step=state.get("step"))

        graph = build_graph(runtime, checkpoints.saver)
        state_manager.task_status(task_id, "running", role=spec.name,
                                  workdir=str(workdir))
        final = run_graph(graph, state, thread_id, runtime,
                          self.settings.graph_recursion_limit)
        return dict(final.get("outcome") or {"result": "failed",
                                            "summary": "no outcome produced"})