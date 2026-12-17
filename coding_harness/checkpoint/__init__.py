from .step_log import DurableStepLog, safe_thread_id
from .saver import build_checkpointer

__all__ = ["DurableStepLog", "safe_thread_id", "build_checkpointer", "CheckpointManager"]


class CheckpointManager:
    """Facade over the two complementary checkpoint layers.

    * LangGraph saver (``build_checkpointer``): in-process time travel,
      interrupt/resume via the compiled graph.
    * ``DurableStepLog``: one JSON line per step, survives process crashes,
      zero third-party deps; the cross-process recovery path.
    """

    def __init__(self, settings, thread_id: str = "default"):
        self.settings = settings
        self.thread_id = thread_id
        self.step_log = DurableStepLog(settings.checkpoint_dir)
        self.saver = build_checkpointer(settings, thread_id=thread_id)

    def resume_state(self):
        return self.step_log.resume_state(self.thread_id, self.settings)

    def append(self, node: str, state: dict) -> int:
        return self.step_log.append(self.thread_id, node, state)

    def history(self):
        return self.step_log.history(self.thread_id)

    def replay(self, upto_seq: int):
        return self.step_log.replay(self.thread_id, upto_seq)