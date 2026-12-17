"""Action verbs: the ONLY executable building blocks declarative skills may use.

Security model: a skill.yaml composes registered verbs and passes parameters;
it can never introduce arbitrary Python or shell. Templates render with
StrictUndefined from the pack directory, validation runs only whitelisted
validation tools, publishing always ends at a PR (no merge verb exists).

Verbs (logic migrated 1:1 from the former ansible_cicd.py / vuln_fix.py):
* render_templates      – pack templates + project vars -> candidate files
* validate              – whitelisted validation tools -> report JSON
* analyze_alerts        – Dependabot alerts -> fix availability/conflicts
* upgrade_dependencies  – candidate pins + local regression verification
* publish_pr            – gate on report -> vault -> branch/commit -> PR
"""

from __future__ import annotations

import json
import logging
import os
import secrets as pysecrets
import subprocess
import sys
import time
from pathlib import Path

from jinja2 import Environment, StrictUndefined
from packaging.requirements import InvalidRequirement, Requirement
from packaging.version import InvalidVersion, Version

from ..github.workflows import render_deploy_verify, render_security_fix_verify

log = logging.getLogger("coding_harness.skills")

_env = Environment(undefined=StrictUndefined, keep_trailing_newline=True)

WORKFLOW_RENDERERS = {
    "deploy-verify": render_deploy_verify,
    "security-fix-verify": render_security_fix_verify,
}
VALIDATION_TOOLS = {"ansible_lint", "ansible_syntax_check"}


class _SafeDict(dict):
    def __missing__(self, key):
        raise KeyError(f"unknown variable {key!r} in skill default")


def _resolve_vars(project, defaults: dict) -> dict:
    """project.vars win; defaults fill gaps and may reference earlier vars."""
    variables = dict(project.vars)
    resolved: dict = {}
    for key, default in (defaults or {}).items():
        if key in variables:
            resolved[key] = variables[key]
        elif isinstance(default, str):
            fmt = _SafeDict({"__project__": project.name, **resolved, **variables})
            resolved[key] = default.format_map(fmt)
        else:
            resolved[key] = default
    return {**resolved, **variables}


def _render_workflow(params_wf: dict, variables: dict, rt) -> Path:
    renderer = WORKFLOW_RENDERERS[params_wf["renderer"]]
    wanted = params_wf.get("vars") or []
    wf_vars = {k: variables[k] for k in wanted if k in variables}
    dest = rt.workdir / params_wf["dest"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(renderer(wf_vars), encoding="utf-8")
    return dest


# --------------------------------------------------------------- render_templates
def render_templates(params: dict, args: dict, rt, ctx: dict) -> str:
    project = rt.project
    if project is None:
        return "ERROR: no project profile bound to this run"
    templates: dict = params["templates"]
    requested = args.get("templates") or sorted(templates)
    unknown = [t for t in requested if t not in templates]
    if unknown:
        return f"ERROR: templates not in whitelist: {unknown}"
    try:
        variables = _resolve_vars(project, params.get("defaults") or {})
    except KeyError as exc:
        return f"ERROR: {exc}"
    dest_root = rt.workdir / params.get("dest", ".")
    written = []
    for rel in requested:
        source = ctx["pack_dir"] / templates[rel]
        target = dest_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        rendered = _env.from_string(source.read_text(encoding="utf-8")).render(**variables)
        if not rendered.endswith("\n"):
            rendered += "\n"        # text deliverables end with a newline (lint rule)
        target.write_text(rendered, encoding="utf-8")
        written.append(str(target.relative_to(rt.workdir)))
    if params.get("workflow"):
        dest = _render_workflow(params["workflow"], variables, rt)
        written.append(str(dest.relative_to(rt.workdir)))
    return json.dumps({"generated": written, "templates_used": requested,
                       "note": "candidate changes only; validate then publish"},
                      ensure_ascii=False)


# ---------------------------------------------------------------------- validate
def _run_tool(rt, name: str, args: dict) -> dict:
    out = rt.dispatch(name, args)
    exit_code = 0
    if "(exit " in out:
        try:
            exit_code = int(out.rsplit("(exit ", 1)[1].rstrip(")"))
        except ValueError:
            exit_code = -1
    return {"exit": exit_code, "output": out[-4000:]}


def validate(params: dict, args: dict, rt, ctx: dict) -> str:
    report: dict = {}
    exits = {}
    for check in params["checks"]:
        if check["tool"] not in VALIDATION_TOOLS:
            return f"ERROR: validation tool not allowed: {check['tool']!r}"
        result = _run_tool(rt, check["tool"], check.get("args") or {})
        report[check["name"]] = result
        exits[f"{check['name']}_exit"] = result["exit"]
    report.update(params.get("extra") or {})
    report["validated_at"] = time.time()
    report["passed"] = all(v["exit"] == 0 for v in report.values()
                           if isinstance(v, dict) and "exit" in v)
    path = rt.workdir / params["report"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return json.dumps({"passed": report["passed"], **exits,
                       "report": str(path.relative_to(rt.workdir))},
                      ensure_ascii=False)


# ---------------------------------------------------------------- analyze_alerts
def _read_requirements(rt, rel: str) -> tuple[list[str], dict[str, Requirement]]:
    path = rt.workdir / rel
    if not path.exists():
        return [], {}
    lines = path.read_text(encoding="utf-8").splitlines()
    parsed: dict[str, Requirement] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            req = Requirement(stripped)
            parsed[req.name.lower()] = req
        except InvalidRequirement:
            continue
    return lines, parsed


def _pypi_has_version(package: str, version: str) -> bool | None:
    """Live availability check; None = could not verify (offline/network)."""
    try:
        import httpx
        resp = httpx.get(f"https://pypi.org/pypi/{package}/json", timeout=10.0)
        if resp.status_code != 200:
            return None
        releases = resp.json().get("releases") or {}
        return version in releases
    except Exception:  # noqa: BLE001
        return None


def analyze_alerts(params: dict, args: dict, rt, ctx: dict) -> str:
    project = rt.project
    if project is None:
        return "ERROR: no project profile bound to this run"
    alerts = rt.github.list_dependabot_alerts(project.repo)
    _, parsed = _read_requirements(rt, params.get("requirements", "requirements.txt"))
    live = rt.settings.github_mode == "live"
    analyses = []
    for alert in alerts:
        dep = (alert.get("dependency") or {}).get("package") or {}
        package = str(dep.get("name") or "")
        vuln = alert.get("security_vulnerability") or {}
        patched = ((vuln.get("first_patched_version") or {}).get("identifier")) or ""
        advisory = alert.get("security_advisory") or {}
        current = parsed.get(package.lower())
        current_spec = str(current.specifier) if current else "(not pinned)"
        entry = {
            "alert_number": alert.get("number"),
            "package": package,
            "ecosystem": dep.get("ecosystem"),
            "severity": advisory.get("severity"),
            "cve": advisory.get("cve_id") or advisory.get("ghsa_id"),
            "summary": advisory.get("summary", ""),
            "vulnerable_range": vuln.get("vulnerable_version_range"),
            "current_constraint": current_spec,
            "first_patched_version": patched or None,
            "fix_available": bool(patched),
            "conflicts": [],
            "action": "no-fix-available",
        }
        if patched:
            try:
                pv = Version(patched)
                if live:
                    available = _pypi_has_version(package, patched)
                    if available is False:
                        entry["fix_available"] = False
                        entry["action"] = "patched-version-not-on-registry"
                for name, req in parsed.items():
                    if name == package.lower() and req.specifier and not req.specifier.contains(pv):
                        entry["conflicts"].append(
                            f"current pin {req} excludes patched {patched}")
                if entry["fix_available"]:
                    entry["action"] = "upgrade"
                    entry["candidate"] = f"{package}=={patched}"
            except InvalidVersion:
                entry["action"] = "unparsable-patched-version"
        analyses.append(entry)
    report = {"repo": project.repo, "alerts": len(alerts),
              "upgradeable": sum(1 for a in analyses if a["action"] == "upgrade"),
              "analyses": analyses, "scanned_at": time.time()}
    out = rt.workdir / params["report"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return json.dumps({"alerts": report["alerts"], "upgradeable": report["upgradeable"],
                       "report": str(out.relative_to(rt.workdir)),
                       "actions": {a["package"]: a["action"] for a in analyses}},
                      ensure_ascii=False)


# ---------------------------------------------------------- upgrade_dependencies
def upgrade_dependencies(params: dict, args: dict, rt, ctx: dict) -> str:
    analysis_path = rt.workdir / params["analysis"]
    if not analysis_path.exists():
        step = ctx["steps"].get(params.get("analysis_step", ""), {})
        return f"ERROR: run {step.get('tool', 'the scan step')} first"
    analysis = json.loads(analysis_path.read_text(encoding="utf-8"))
    requirements_rel = params.get("requirements", "requirements.txt")
    lines, _ = _read_requirements(rt, requirements_rel)
    upgrades = {a["package"].lower(): a["candidate"]
                for a in analysis["analyses"] if a["action"] == "upgrade"}
    new_lines, applied = [], []
    for line in lines:
        stripped = line.strip()
        replaced = False
        if stripped and not stripped.startswith("#"):
            try:
                req = Requirement(stripped)
                if req.name.lower() in upgrades:
                    new_lines.append(upgrades[req.name.lower()])
                    applied.append(req.name)
                    replaced = True
            except InvalidRequirement:
                pass
        if not replaced:
            new_lines.append(line)
    for pkg, candidate in upgrades.items():
        if pkg not in {p.lower() for p in applied}:
            new_lines.append(candidate)
            applied.append(pkg)
    (rt.workdir / requirements_rel).write_text("\n".join(new_lines) + "\n",
                                               encoding="utf-8")

    verification = {"applied_upgrades": applied, "tests": None,
                    "note": params.get("verification_note",
                                       "container build/deploy verification runs in CI")}
    tests_rel = params.get("tests", "tests")
    tests_dir = rt.workdir / tests_rel
    if tests_dir.exists():
        proc = subprocess.run([sys.executable, "-m", "pytest", "-q", tests_rel],
                              cwd=str(rt.workdir), capture_output=True, text=True,
                              timeout=300)
        verification["tests"] = {"exit": proc.returncode,
                                 "output": (proc.stdout + proc.stderr)[-3000:]}
        passed = proc.returncode == 0
    else:
        verification["tests"] = {"exit": None, "output": "no tests directory"}
        passed = bool(applied)
    report = {"passed": passed, "verification": verification,
              "analyses": analysis["analyses"], "fixed_at": time.time()}
    out = rt.workdir / params["report"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return json.dumps({"passed": passed, "applied": applied,
                       "report": str(out.relative_to(rt.workdir))}, ensure_ascii=False)


# -------------------------------------------------------------------- publish_pr
def _ensure_vault_password_file(rt) -> Path:
    existing = os.environ.get("ANSIBLE_VAULT_PASSWORD_FILE")
    if existing and Path(existing).exists():
        return Path(existing)
    pwfile = (Path(rt.settings.var_dir) / "secrets" / "vault-pass").resolve()
    pwfile.parent.mkdir(parents=True, exist_ok=True)
    if not pwfile.exists():
        pwfile.write_text(pysecrets.token_urlsafe(32), encoding="utf-8")
        pwfile.chmod(0o600)
    os.environ["ANSIBLE_VAULT_PASSWORD_FILE"] = str(pwfile)
    return pwfile


def publish_pr(params: dict, args: dict, rt, ctx: dict) -> str:
    project = rt.project
    if project is None:
        return "ERROR: no project profile bound to this run"
    report_path = rt.workdir / params["requires_report"]
    if not report_path.exists():
        step = ctx["steps"].get(params.get("requires_step", ""), {})
        return (f"ERROR: run {step.get('tool', 'the validation step')} first; "
                "publish requires a report")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not report.get("passed"):
        failure = {
            "published": False,
            "reason": params.get("failure_reason", "validation failed; fix candidates first"),
            "failed_checks": report.get("verification"),
            "report": report,
        }
        on_failure = params.get("on_failure")
        if on_failure:
            failure["human_recommendations"] = on_failure.get("recommendations") or []
            out = rt.workdir / on_failure["report"]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(failure, ensure_ascii=False, indent=2),
                           encoding="utf-8")
        return json.dumps(failure, ensure_ascii=False)

    secret_sources: dict = {}
    vault_file = None
    if params.get("vault"):
        _ensure_vault_password_file(rt)
        vault_blocks = []
        for name in project.secrets:
            env_key = f"HARNESS_SECRET_{name.upper()}"
            value = os.environ.get(env_key)
            if value is None:
                value = pysecrets.token_urlsafe(24)
                secret_sources[name] = ("generated (offline convenience; set "
                                        f"{env_key} to supply a real value)")
            else:
                secret_sources[name] = f"env:{env_key}"
            encrypted = rt.dispatch("vault_encrypt_string",
                                    {"content": value, "name": f"vault_{name}"})
            if encrypted.startswith("ERROR"):
                return f"ERROR: vault encryption failed for {name}: {encrypted}"
            vault_blocks.append(encrypted)
        vault_file = rt.workdir / params["vault"]["dest"]
        vault_file.parent.mkdir(parents=True, exist_ok=True)
        vault_file.write_text("---\n" + "\n".join(vault_blocks) + "\n", encoding="utf-8")

    if params.get("workflow"):
        _render_workflow(params["workflow"], dict(project.vars), rt)

    fmt = _SafeDict({"__project__": project.name,
                     "app_name": project.vars.get("app_name", project.name),
                     **project.vars})
    branch = str(args.get("branch") or
                 (params.get("branch_prefix", "agent/").format_map(fmt)
                  + str(int(time.time()))))
    files: dict[str, str] = {}
    for rel in params.get("include_files") or []:
        p = rt.workdir / rel
        if not p.exists():
            return f"ERROR: publish include file missing: {rel}"
        files[rel] = p.read_text(encoding="utf-8")
    prefixes = tuple(params.get("include_prefixes") or [])
    if prefixes:
        for p in sorted(rt.workdir.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(rt.workdir).as_posix()
            if rel.startswith(prefixes):
                files[rel] = p.read_text(encoding="utf-8")

    body = params.get("body", "")
    if secret_sources:
        body += f"\n\nSecret sources: {json.dumps(secret_sources, ensure_ascii=False)}"
    if params.get("attach_checks"):
        body += ("\n\n```json\n"
                 + json.dumps(report.get("verification", {}),
                              ensure_ascii=False, indent=2)[:3000] + "\n```")
    gh = rt.github
    gh.create_branch(project.repo, branch, base="main")
    gh.commit_files(project.repo, branch, files,
                    params.get("commit_message", "agent candidate change")
                    .format(project=project.name))
    pr = gh.create_pr(project.repo,
                      title=params.get("title", "agent candidate").format(project=project.name),
                      body=body, head=branch, base="main", checks=report)
    if rt.state is not None:
        rt.state.record_event("pr_created", repo=project.repo, branch=branch,
                              pr=pr.get("number"), skill=ctx["skill_name"])
    if vault_file is not None and rt.controller is not None:
        rt.controller.register_artifact(vault_file, "vault_encrypted_vars")
    result = {"published": True, "pr": pr, "branch": branch, "files": sorted(files)}
    if secret_sources:
        result["secret_sources"] = secret_sources
    return json.dumps(result, ensure_ascii=False, default=str)


# ---------------------------------------------------------------------- registry
ACTIONS = {
    "render_templates": render_templates,
    "validate": validate,
    "analyze_alerts": analyze_alerts,
    "upgrade_dependencies": upgrade_dependencies,
    "publish_pr": publish_pr,
}

#: model-facing argument schemas per action (steps may not widen these)
ACTION_ARG_SCHEMAS = {
    "render_templates": {"type": "object",
                         "properties": {"templates": {"type": "array",
                                                      "items": {"type": "string"}}}},
    "validate": {"type": "object", "properties": {}},
    "analyze_alerts": {"type": "object", "properties": {}},
    "upgrade_dependencies": {"type": "object", "properties": {}},
    "publish_pr": {"type": "object",
                   "properties": {"branch": {"type": "string"}}},
}


def run_action(action: str, params: dict, args: dict, rt, ctx: dict) -> str:
    fn = ACTIONS.get(action)
    if fn is None:
        return f"ERROR: unknown action {action!r}"
    return fn(params or {}, args or {}, rt, ctx)