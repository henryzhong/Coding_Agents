"""Configuration: every knob comes from the environment, secrets stay in memory.

Pattern ported from harness_next_mem/config.py: a frozen Settings dataclass
built by ``from_env()``, a ``describe()`` that never prints credentials, and
``warnings()`` for non-fatal misconfiguration that must be visible before a run.

LLM providers (``CODING_HARNESS_LLM``):
* ``deepseek`` (default) – https://api.deepseek.com, model ``deepseek-flash``
  (= DeepSeek-V4.1-Flash-1214); fallback ``deepseek-v4-pro``.
* ``ark``              – legacy Volcano Ark OpenAI-compatible endpoint.
* ``fake``             – deterministic offline driver (tests/demo).

When ``from_env()`` reads the real process environment it first loads a local
``.env`` file (gitignored) without overriding already-set variables.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEEPSEEK_DEFAULT_BASE = "https://api.deepseek.com"
DEEPSEEK_DEFAULT_MODEL = "deepseek-flash"          # DeepSeek-V4.1-Flash-1214
DEEPSEEK_DEFAULT_FALLBACK = "deepseek-v4-pro"
ARK_DEFAULT_BASE = "https://ark.cn-beijing.volces.com/api/v3"
ARK_DEFAULT_MODEL = "kimi-k3-1-pro-261024"
ARK_DEFAULT_FALLBACK = "deepseek-v4-1-flash-261017"


def _flag(raw: str | None, default: bool) -> bool:
    if raw is None or raw == "":
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on", "enabled"}


def _int(raw: str | None, default: int) -> int:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _float(raw: str | None, default: float) -> float:
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return default


def load_env_file(path: str | Path) -> None:
    """Load KEY=VALUE lines into os.environ without overriding existing vars."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Settings:
    # ---- LLM transport (provider-resolved) --------------------------------
    llm_impl: str = "deepseek"                # deepseek | ark | fake
    llm_base_url: str = DEEPSEEK_DEFAULT_BASE
    llm_api_key: str = ""                     # secret, never logged
    primary_model: str = DEEPSEEK_DEFAULT_MODEL
    fallback_model: str = DEEPSEEK_DEFAULT_FALLBACK
    # disabled by default: thinking mode burns output budget and slows the
    # tool-call loop dramatically; enable explicitly for deep-reasoning jobs
    thinking: str = "disabled"                # enabled | disabled | off(omit)
    llm_max_tokens: int = 16384
    llm_timeout: float = 300.0
    llm_timeout_after_error: float = 150.0
    fallback_max_switches: int = 1
    fallback_error_threshold: int = 2

    # ---- engine guards ------------------------------------------------------
    max_steps: int = 40
    context_budget: int = 140_000
    empty_response_retries: int = 2
    llm_error_streak_cap: int = 3
    llm_error_cap: int = 8
    tool_retry_max_attempts: int = 2
    graph_recursion_limit: int = 240
    task_timeout_sec: int = 1800

    # ---- persistence --------------------------------------------------------
    var_dir: str = "var"
    checkpoint_backend: str = "file"          # none | memory | file
    resume_on_restart: bool = True

    # ---- memory -------------------------------------------------------------
    memory_store_dir: str = ""                # empty -> <var>/memory
    graphiti_enabled: bool = True
    graphiti_db_path: str = ""                # empty -> <var>/memory/graphiti
    graphiti_llm_model: str = ""              # empty -> primary_model
    # DeepSeek has NO embeddings endpoint: leave these unset to use the
    # deterministic offline embedder, or point them at any OpenAI-compatible
    # embeddings provider explicitly.
    embedder_base_url: str = ""
    embedder_api_key: str = ""
    embedder_model: str = ""
    embedder_dim: int = 1024

    # ---- GitHub -------------------------------------------------------------
    github_mode: str = "offline"              # offline | live
    github_token: str = ""                    # secret, never logged
    github_api_base: str = "https://api.github.com"
    github_offline_root: str = ""             # empty -> <var>/github_offline
    pr_rate_limit_per_hour: int = 5

    # ---- platform -----------------------------------------------------------
    projects_file: str = "projects/projects.yaml"
    skills_dir: str = ""                      # external declarative skill packs
    max_parallel_tasks: int = 1
    continue_on_error: bool = False
    extra: dict = field(default_factory=dict)

    # ------------------------------------------------------------------
    @classmethod
    def from_env(cls, env: dict | None = None) -> "Settings":
        if env is None:
            load_env_file(Path.cwd() / ".env")
            e = os.environ
        else:
            e = env
        d = cls()
        impl = (e.get("CODING_HARNESS_LLM") or d.llm_impl).strip().lower()
        override_model = (e.get("CODING_HARNESS_PRIMARY_MODEL") or "").strip()
        override_fallback = (e.get("CODING_HARNESS_FALLBACK_MODEL") or "").strip()
        if impl == "ark":
            base = (e.get("ARK_BASE_URL") or ARK_DEFAULT_BASE).rstrip("/")
            key = e.get("ARK_API_KEY") or ""
            primary = override_model or (e.get("ARK_MODEL") or ARK_DEFAULT_MODEL).strip()
            fallback = override_fallback or ARK_DEFAULT_FALLBACK
        else:
            base = (e.get("DEEPSEEK_BASE_URL") or DEEPSEEK_DEFAULT_BASE).rstrip("/")
            key = e.get("DEEPSEEK_API_KEY") or ""
            primary = override_model or (e.get("DEEPSEEK_MODEL")
                                         or DEEPSEEK_DEFAULT_MODEL).strip()
            fallback = override_fallback or DEEPSEEK_DEFAULT_FALLBACK
        var_dir = e.get("CODING_HARNESS_VAR") or d.var_dir
        return cls(
            llm_impl=impl,
            llm_base_url=base,
            llm_api_key=key,
            primary_model=primary,
            fallback_model=fallback,
            thinking=(e.get("CODING_HARNESS_THINKING") or e.get("ARK_THINKING")
                      or d.thinking).strip().lower(),
            llm_max_tokens=_int(e.get("CODING_HARNESS_LLM_MAX_TOKENS"), d.llm_max_tokens),
            llm_timeout=_float(e.get("CODING_HARNESS_LLM_TIMEOUT"), d.llm_timeout),
            llm_timeout_after_error=_float(e.get("CODING_HARNESS_LLM_TIMEOUT_AFTER_ERROR"),
                                           d.llm_timeout_after_error),
            fallback_max_switches=_int(e.get("CODING_HARNESS_FALLBACK_MAX_SWITCHES"),
                                       d.fallback_max_switches),
            fallback_error_threshold=_int(e.get("CODING_HARNESS_FALLBACK_ERROR_THRESHOLD"),
                                          d.fallback_error_threshold),
            max_steps=_int(e.get("CODING_HARNESS_MAX_STEPS"), d.max_steps),
            context_budget=_int(e.get("CODING_HARNESS_CONTEXT_BUDGET"), d.context_budget),
            empty_response_retries=_int(e.get("CODING_HARNESS_EMPTY_RESPONSE_RETRIES"),
                                        d.empty_response_retries),
            llm_error_cap=_int(e.get("CODING_HARNESS_LLM_ERROR_CAP"), d.llm_error_cap),
            tool_retry_max_attempts=_int(e.get("CODING_HARNESS_TOOL_RETRY"),
                                         d.tool_retry_max_attempts),
            graph_recursion_limit=_int(e.get("CODING_HARNESS_RECURSION_LIMIT"),
                                       d.graph_recursion_limit),
            task_timeout_sec=_int(e.get("CODING_HARNESS_TASK_TIMEOUT"), d.task_timeout_sec),
            var_dir=var_dir,
            checkpoint_backend=(e.get("CODING_HARNESS_CHECKPOINT_BACKEND")
                                or d.checkpoint_backend).strip().lower(),
            resume_on_restart=_flag(e.get("CODING_HARNESS_RESUME"), True),
            memory_store_dir=e.get("CODING_HARNESS_MEMORY_STORE") or "",
            graphiti_enabled=_flag(e.get("CODING_HARNESS_GRAPHITI"), True),
            graphiti_db_path=e.get("CODING_HARNESS_GRAPHITI_DB") or "",
            graphiti_llm_model=e.get("CODING_HARNESS_GRAPHITI_MODEL") or "",
            embedder_base_url=(e.get("CODING_HARNESS_EMBEDDER_BASE_URL") or "").rstrip("/"),
            embedder_api_key=e.get("CODING_HARNESS_EMBEDDER_API_KEY") or "",
            embedder_model=(e.get("CODING_HARNESS_EMBEDDER_MODEL") or "").strip(),
            embedder_dim=_int(e.get("CODING_HARNESS_EMBEDDER_DIM"), d.embedder_dim),
            github_mode=(e.get("CODING_HARNESS_GITHUB_MODE") or d.github_mode).strip().lower(),
            github_token=e.get("GITHUB_TOKEN") or "",
            github_api_base=(e.get("GITHUB_API_BASE") or d.github_api_base).rstrip("/"),
            github_offline_root=e.get("CODING_HARNESS_GITHUB_ROOT") or "",
            pr_rate_limit_per_hour=_int(e.get("CODING_HARNESS_PR_RATE_LIMIT"),
                                        d.pr_rate_limit_per_hour),
            projects_file=e.get("CODING_HARNESS_PROJECTS") or d.projects_file,
            skills_dir=e.get("CODING_HARNESS_SKILLS_DIR") or "",
            max_parallel_tasks=_int(e.get("CODING_HARNESS_MAX_PARALLEL"), d.max_parallel_tasks),
            continue_on_error=_flag(e.get("CODING_HARNESS_CONTINUE_ON_ERROR"), False),
        )

    # ------------------------------------------------------------------
    @property
    def runs_dir(self) -> Path:
        return Path(self.var_dir) / "runs"

    @property
    def checkpoint_dir(self) -> Path:
        return Path(self.var_dir) / "checkpoints"

    @property
    def memory_dir(self) -> Path:
        return Path(self.memory_store_dir) if self.memory_store_dir else Path(self.var_dir) / "memory"

    @property
    def graphiti_path(self) -> Path:
        return Path(self.graphiti_db_path) if self.graphiti_db_path else self.memory_dir / "graphiti"

    @property
    def github_root(self) -> Path:
        return Path(self.github_offline_root) if self.github_offline_root else Path(self.var_dir) / "github_offline"

    def describe(self) -> dict:
        """Safe for logs: never includes API keys or tokens."""
        return {
            "llm_impl": self.llm_impl,
            "primary_model": self.primary_model,
            "fallback_model": self.fallback_model,
            "llm_base_url": self.llm_base_url,
            "api_key_configured": bool(self.llm_api_key),
            "thinking": self.thinking,
            "max_steps": self.max_steps,
            "context_budget": self.context_budget,
            "checkpoint_backend": self.checkpoint_backend,
            "resume_on_restart": self.resume_on_restart,
            "memory_store_dir": str(self.memory_dir),
            "graphiti_enabled": self.graphiti_enabled,
            "graphiti_db_path": str(self.graphiti_path),
            "embedder_model": self.embedder_model or "(deterministic offline)",
            "github_mode": self.github_mode,
            "github_token_configured": bool(self.github_token),
            "pr_rate_limit_per_hour": self.pr_rate_limit_per_hour,
            "projects_file": self.projects_file,
            "skills_dir": self.skills_dir or "(built-in packs only)",
            "var_dir": self.var_dir,
        }

    def warnings(self) -> list[str]:
        out: list[str] = []
        if self.llm_impl in ("deepseek", "ark") and not self.llm_api_key:
            env_key = "DEEPSEEK_API_KEY" if self.llm_impl == "deepseek" else "ARK_API_KEY"
            out.append(f"llm_impl={self.llm_impl} but {env_key} is unset; live LLM calls "
                       "will fail (use CODING_HARNESS_LLM=fake for offline runs)")
        if self.llm_impl not in ("deepseek", "ark", "fake"):
            out.append(f"unknown llm_impl={self.llm_impl!r}; treating as deepseek")
        if self.checkpoint_backend == "none":
            out.append("checkpoint backend 'none': runs cannot resume after a crash")
        if self.github_mode == "live" and not self.github_token:
            out.append("github_mode=live but GITHUB_TOKEN is unset")
        if self.github_mode not in ("offline", "live"):
            out.append(f"unknown github_mode={self.github_mode!r}; using offline")
        if self.graphiti_enabled and self.llm_impl == "fake":
            out.append("graphiti with fake LLM: entity extraction is stubbed; "
                       "semantic graph quality is test-only")
        if self.graphiti_enabled and not self.embedder_api_key:
            out.append("no embeddings endpoint configured (DeepSeek has none); "
                       "graphiti uses the deterministic offline embedder — set "
                       "CODING_HARNESS_EMBEDDER_BASE_URL/_API_KEY/_MODEL for real "
                       "semantic search")
        return out