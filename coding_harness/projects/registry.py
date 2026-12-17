"""Multi-project registry: per-project profiles drive differentiated output.

A profile pins the repo, tech stack, deployment variables and secret names.
Variable validation happens HERE (before any generation), so a malformed
profile can never reach a template — the policy engine's variable-validation
boundary starts at load time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_VAR_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_REQUIRED_VARS = ("app_name", "python_version", "deploy_port")


class ProjectError(ValueError):
    pass


@dataclass
class ProjectProfile:
    name: str
    repo: str
    tech_stack: list[str] = field(default_factory=list)
    vars: dict = field(default_factory=dict)
    secrets: list[str] = field(default_factory=list)
    protected_branches: tuple[str, ...] = ("main", "master")
    source_dir: str = ""                  # optional seed workdir for the sandbox

    def validate(self) -> None:
        if not self.repo:
            raise ProjectError(f"project {self.name}: repo is required")
        for key in _REQUIRED_VARS:
            if key not in self.vars:
                raise ProjectError(f"project {self.name}: missing var {key!r}")
        for key, value in self.vars.items():
            if not _VAR_NAME.match(str(key)):
                raise ProjectError(f"project {self.name}: bad var name {key!r}")
            if isinstance(value, (dict, list)):
                raise ProjectError(f"project {self.name}: var {key!r} must be scalar")
        port = self.vars.get("deploy_port")
        if not isinstance(port, int) or not (1 <= port <= 65535):
            raise ProjectError(f"project {self.name}: deploy_port must be 1..65535")
        for secret in self.secrets:
            if not _VAR_NAME.match(str(secret)):
                raise ProjectError(f"project {self.name}: bad secret name {secret!r}")


class ProjectRegistry:
    def __init__(self, profiles: dict[str, ProjectProfile]):
        self.profiles = profiles

    @classmethod
    def load(cls, path: str | Path) -> "ProjectRegistry":
        p = Path(path)
        if not p.exists():
            return cls({})
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        profiles: dict[str, ProjectProfile] = {}
        for name, raw in (data.get("projects") or {}).items():
            profile = ProjectProfile(
                name=name,
                repo=str(raw.get("repo") or ""),
                tech_stack=list(raw.get("tech_stack") or []),
                vars=dict(raw.get("vars") or {}),
                secrets=list(raw.get("secrets") or []),
                protected_branches=tuple(raw.get("protected_branches") or ("main", "master")),
                source_dir=str(raw.get("source_dir") or ""))
            profile.validate()
            profiles[name] = profile
        return cls(profiles)

    def get(self, name: str) -> ProjectProfile:
        if name not in self.profiles:
            raise ProjectError(f"unknown project {name!r}; "
                               f"known: {sorted(self.profiles)}")
        return self.profiles[name]

    def names(self) -> list[str]:
        return sorted(self.profiles)