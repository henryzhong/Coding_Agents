"""Skill registry: built-in declarative packs + external pack discovery.

A pack is a directory with ``skill.yaml`` (+ template files). Built-ins ship
inside the package (``skills/packs/``); external packs are discovered from
``skills_dir`` (CLI/API argument or CODING_HARNESS_SKILLS_DIR). An external
pack with the same name OVERRIDES the built-in — that is the pluggability
contract — and the override is logged.

Security: packs are data, never code. Invalid external packs are skipped with
a warning (a broken third-party pack must not take down the platform);
invalid built-in packs raise, because that is a packaging bug.
"""

from __future__ import annotations

import logging
from pathlib import Path

from .base import Skill
from .declarative import DeclarativeSkill, SkillManifestError, load_pack

log = logging.getLogger("coding_harness.skills")

BUILTIN_PACKS = Path(__file__).parent / "packs"


def build_skill_registry(skills_dir: str | Path | None = None) -> dict[str, Skill]:
    registry: dict[str, Skill] = {}
    for manifest in sorted(BUILTIN_PACKS.glob("*/skill.yaml")):
        skill = load_pack(manifest.parent)      # built-in errors are fatal
        registry[skill.name] = skill
    if skills_dir:
        root = Path(skills_dir)
        if root.is_dir():
            for manifest in sorted(root.glob("*/skill.yaml")):
                try:
                    skill = load_pack(manifest.parent)
                except Exception as exc:  # noqa: BLE001
                    log.warning("[skills] skipping invalid pack %s: %s",
                                manifest.parent, exc)
                    continue
                if skill.name in registry:
                    log.info("[skills] external pack overrides built-in %r", skill.name)
                registry[skill.name] = skill
    return registry


__all__ = ["build_skill_registry", "DeclarativeSkill", "SkillManifestError", "load_pack"]