from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from coding_harness.config import Settings  # noqa: E402


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings.from_env({
        "CODING_HARNESS_VAR": str(tmp_path / "var"),
        "CODING_HARNESS_LLM": "fake",
        "CODING_HARNESS_GRAPHITI": "0",
        "CODING_HARNESS_GITHUB_MODE": "offline",
        "CODING_HARNESS_PROJECTS": str(ROOT / "projects" / "projects.yaml"),
    })


@pytest.fixture
def sample_project_dir() -> Path:
    return ROOT / "examples" / "sample_project"


@pytest.fixture
def engine_env(tmp_path, settings):
    """Assemble a full pipeline runtime around a swappable LLM."""
    from coding_harness.checkpoint import CheckpointManager
    from coding_harness.context.manager import ContextManager
    from coding_harness.controller.controller import ExecutionController
    from coding_harness.controller.policy import PolicyEngine
    from coding_harness.engine.state import initial_step_state
    from coding_harness.engine.workflow import EngineRuntime, build_graph
    from coding_harness.state.manager import StateManager
    from coding_harness.tools import build_default_runtime

    def make(llm, allowed=None, task_id="t"):
        state_mgr = StateManager(tmp_path / "run")
        state_mgr.start_run("r", {"goal": "test"})
        tools = build_default_runtime(settings, tmp_path / "wd", state_mgr)
        ckpt = CheckpointManager(settings, f"r-{task_id}")
        controller = ExecutionController(state_mgr, PolicyEngine(), ckpt)
        context = ContextManager(settings)
        runtime = EngineRuntime(
            settings=settings, llm=llm, tools=tools, controller=controller,
            context=context, state=state_mgr,
            allowed_tools=allowed or ["bash", "read_file", "write_file",
                                      "list_dir", "finish"])
        state = initial_step_state(run_name="r", task_id=task_id,
                                   instruction="test task",
                                   logs_dir=str(tmp_path / "logs"),
                                   trial_timeout=120, system="test system")
        graph = build_graph(runtime, ckpt.saver)
        return graph, state, runtime, state_mgr, ckpt

    return make