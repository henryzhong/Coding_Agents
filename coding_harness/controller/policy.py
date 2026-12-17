"""Policy engine: declarative safety rules over every tool call and artifact.

Design boundary of the platform: the agent only ever produces *candidate*
changes. Policies enforce that boundary mechanically:

* destructive commands are denied (substring/regex denylist, deliberately
  over-rejecting: a benchmark-grade harness prefers one false denial over
  one deleted workspace);
* file writes are sandboxed to the task workdir;
* protected branches are never written directly; PRs are never auto-merged;
* PR creation is rate-limited per repo;
* high-confidence secret patterns may only land in vault-encrypted files;
* a subagent may only call tools granted to its role.

Every decision is auditable (the controller writes it to events.jsonl).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Decision:
    action: str                     # allow | deny | require_approval
    rule: str
    reason: str = ""

    @property
    def allowed(self) -> bool:
        return self.action == "allow"


ALLOW = Decision("allow", "default")

DESTRUCTIVE_PATTERNS = [
    r"rm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+)+/(\s|$|\*)",   # rm -rf / or /...
    r"rm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+~",
    r"mkfs(\.|\s)",
    r"dd\s+.*of=/dev/",
    r"\b(shutdown|reboot|halt|poweroff)\b",
    r":\(\)\s*\{.*\};\s*:",                              # fork bomb
    r"(curl|wget)\s+[^|;]*\|\s*(sudo\s+)?(ba)?sh",       # pipe-to-shell
    r"chmod\s+-R\s+777\s+/(\s|$)",
    r"git\s+push\s+.*--force.*\b(main|master)\b",
    r">\s*/dev/sd[a-z]",
]

SECRET_PATTERNS = [
    r"ark-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    r"ghp_[A-Za-z0-9]{30,}",
    r"github_pat_[A-Za-z0-9_]{30,}",
    r"AKIA[0-9A-Z]{16}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"xox[baprs]-[A-Za-z0-9-]{10,}",
]

VAULT_MARKERS = ("$ANSIBLE_VAULT;", "vault_encrypted:")


@dataclass
class PolicyContext:
    workdir: Path
    allowed_tools: set[str] = field(default_factory=set)
    protected_branches: tuple[str, ...] = ("main", "master")
    template_whitelist: set[str] = field(default_factory=set)
    pr_history: list[dict] = field(default_factory=list)   # {repo, at}
    pr_rate_limit_per_hour: int = 5


class PolicyEngine:
    def __init__(self, settings=None):
        self.settings = settings
        self._destructive = [re.compile(p) for p in DESTRUCTIVE_PATTERNS]
        self._secrets = [re.compile(p) for p in SECRET_PATTERNS]

    # ------------------------------------------------------------- pre-checks
    def check(self, tool_name: str, args: dict, ctx: PolicyContext) -> Decision:
        if ctx.allowed_tools and tool_name not in ctx.allowed_tools:
            return Decision("deny", "tool_permission",
                            f"tool {tool_name!r} not granted to this subagent")
        method = getattr(self, f"_check_{tool_name}", None)
        if method is not None:
            return method(args, ctx)
        return ALLOW

    def _check_bash(self, args: dict, ctx: PolicyContext) -> Decision:
        cmd = str(args.get("command") or args.get("cmd") or "")
        for pat in self._destructive:
            if pat.search(cmd):
                return Decision("deny", "destructive_command",
                                f"command matches destructive pattern {pat.pattern!r}")
        return ALLOW

    def _check_write_file(self, args: dict, ctx: PolicyContext) -> Decision:
        path = Path(str(args.get("path") or ""))
        if not path.is_absolute():
            path = ctx.workdir / path
        if not self._within(path, ctx.workdir):
            return Decision("deny", "path_sandbox",
                            f"write outside workdir: {path}")
        content = str(args.get("content") or "")
        if self.contains_secret(content) and not self.is_vault_content(content):
            return Decision("deny", "secret_plaintext",
                            "secret-looking content must be vault-encrypted, "
                            "not written in plaintext")
        return ALLOW

    def _check_git_commit(self, args: dict, ctx: PolicyContext) -> Decision:
        branch = str(args.get("branch") or "")
        if branch in ctx.protected_branches:
            return Decision("deny", "branch_protection",
                            f"direct commit to protected branch {branch!r}; "
                            "use a feature branch + PR")
        return ALLOW

    def _check_github_commit_files(self, args: dict, ctx: PolicyContext) -> Decision:
        branch = str(args.get("branch") or "")
        if branch in ctx.protected_branches:
            return Decision("deny", "branch_protection",
                            f"direct commit to protected branch {branch!r}")
        return ALLOW

    def _check_github_create_pr(self, args: dict, ctx: PolicyContext) -> Decision:
        repo = str(args.get("repo") or "")
        now = time.time()
        recent = [p for p in ctx.pr_history
                  if p.get("repo") == repo and now - float(p.get("at", 0)) < 3600]
        limit = ctx.pr_rate_limit_per_hour
        if len(recent) >= limit:
            return Decision("deny", "pr_rate_limit",
                            f"{len(recent)} PRs for {repo} in the last hour "
                            f"(limit {limit})")
        base = str(args.get("base") or "")
        head = str(args.get("head") or "")
        if head in ctx.protected_branches:
            return Decision("deny", "branch_protection",
                            "PR head cannot be a protected branch")
        if base and head and base == head:
            return Decision("deny", "pr_invalid", "base == head")
        return ALLOW

    def _check_github_merge_pr(self, args: dict, ctx: PolicyContext) -> Decision:
        return Decision("deny", "no_auto_merge",
                        "merging is a human decision; the platform never "
                        "auto-merges PRs")

    def _check_ansible_generate(self, args: dict, ctx: PolicyContext) -> Decision:
        templates = args.get("templates")
        if templates and ctx.template_whitelist:
            bad = [t for t in templates if t not in ctx.template_whitelist]
            if bad:
                return Decision("deny", "template_whitelist",
                                f"templates not whitelisted: {bad}")
        return ALLOW

    # ------------------------------------------------------------ post-checks
    def scan_artifact(self, content: str) -> Decision:
        """Post-execution branch: scan generated content for leaked secrets."""
        if self.contains_secret(content) and not self.is_vault_content(content):
            return Decision("require_approval", "secret_plaintext",
                            "artifact contains secret-looking plaintext; "
                            "human review required before publish")
        return ALLOW

    def contains_secret(self, text: str) -> bool:
        return any(p.search(text or "") for p in self._secrets)

    @staticmethod
    def is_vault_content(text: str) -> bool:
        return any(m in (text or "") for m in VAULT_MARKERS)

    @staticmethod
    def _within(path: Path, root: Path) -> bool:
        try:
            path.resolve().relative_to(root.resolve())
            return True
        except ValueError:
            return False