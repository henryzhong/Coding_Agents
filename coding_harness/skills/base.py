"""Skill contract.

A skill bundles: prompt instructions (injected by the context manager),
tool specs (registered into the tool runtime), a template whitelist (enforced
by the policy engine) and validators. Skills produce CANDIDATE changes; the
publish step always ends at a PR, never at a merge.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..tools.registry import ToolSpec


class Skill(ABC):
    name: str = "skill"

    @abstractmethod
    def instructions(self) -> str: ...

    @abstractmethod
    def tools(self) -> list[ToolSpec]: ...

    def template_whitelist(self) -> set[str]:
        return set()