"""Plan data model: a DAG of subagent tasks with acceptance criteria."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PlanTask:
    id: str
    role: str
    instruction: str
    skill: str = ""
    depends_on: list[str] = field(default_factory=list)
    deliverables: list[str] = field(default_factory=list)
    acceptance: list[str] = field(default_factory=list)
    timeout_sec: int = 0
    max_steps: int = 0
    retries: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.id, "role": self.role, "instruction": self.instruction,
            "skill": self.skill, "depends_on": list(self.depends_on),
            "deliverables": list(self.deliverables),
            "acceptance": list(self.acceptance),
            "timeout_sec": self.timeout_sec, "max_steps": self.max_steps,
            "retries": self.retries,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "PlanTask":
        return cls(
            id=str(raw.get("id") or ""),
            role=str(raw.get("role") or "coder"),
            instruction=str(raw.get("instruction") or ""),
            skill=str(raw.get("skill") or ""),
            depends_on=list(raw.get("depends_on") or []),
            deliverables=list(raw.get("deliverables") or []),
            acceptance=list(raw.get("acceptance") or []),
            timeout_sec=int(raw.get("timeout_sec") or 0),
            max_steps=int(raw.get("max_steps") or 0),
            retries=int(raw.get("retries") or 0))


@dataclass
class Plan:
    job_id: str
    project: str
    goal: str
    tasks: list[PlanTask] = field(default_factory=list)
    source: str = "deterministic"         # deterministic | llm | explicit

    def to_dict(self) -> dict:
        return {"job_id": self.job_id, "project": self.project, "goal": self.goal,
                "source": self.source, "tasks": [t.to_dict() for t in self.tasks]}

    def validate(self) -> None:
        ids = [t.id for t in self.tasks]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate task ids in plan")
        known = set(ids)
        for task in self.tasks:
            for dep in task.depends_on:
                if dep not in known:
                    raise ValueError(f"task {task.id}: unknown dependency {dep!r}")
        # cycle detection (Kahn)
        indeg = {t.id: len(t.depends_on) for t in self.tasks}
        children: dict[str, list[str]] = {t.id: [] for t in self.tasks}
        for t in self.tasks:
            for dep in t.depends_on:
                children[dep].append(t.id)
        queue = [tid for tid, d in indeg.items() if d == 0]
        seen = 0
        while queue:
            tid = queue.pop()
            seen += 1
            for child in children[tid]:
                indeg[child] -= 1
                if indeg[child] == 0:
                    queue.append(child)
        if seen != len(self.tasks):
            raise ValueError("dependency cycle in plan")