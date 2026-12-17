"""Ansible validation + Vault tools.

Local validation is lint + syntax check only. Full deployment / idempotency /
fault-injection verification runs in GitHub Actions containers (the generated
workflow), never on the operator's machine.

Vault passwords are read exclusively from ``ANSIBLE_VAULT_PASSWORD_FILE``;
they are never accepted as tool arguments and never logged.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .registry import ToolSpec


def _bin(name: str) -> str | None:
    candidate = Path(sys.executable).parent / name
    if candidate.exists():
        return str(candidate)
    return shutil.which(name)


def _run(argv: list[str], rt, timeout: int = 180, extra_env: dict | None = None):
    env = dict(os.environ)
    env.setdefault("ANSIBLE_LOCALHOST_WARNING", "0")
    env.setdefault("ANSIBLE_DEPRECATION_WARNINGS", "0")
    # an EMPTY vault-password-file env var makes ansible resolve "" to the
    # cwd and abort with "can not be a directory"; drop it instead
    if not env.get("ANSIBLE_VAULT_PASSWORD_FILE"):
        env.pop("ANSIBLE_VAULT_PASSWORD_FILE", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(argv, cwd=str(rt.workdir), capture_output=True,
                          text=True, timeout=timeout, env=env)


def _fmt(proc) -> str:
    out = (proc.stdout or "") + (proc.stderr or "")
    return f"{out}\n(exit {proc.returncode})"


def _lint(args: dict, rt) -> str:
    binary = _bin("ansible-lint")
    if binary is None:
        return "ERROR: ansible-lint not installed (pip install ansible-lint)"
    target = str(args.get("path") or ".")
    return _fmt(_run([binary, "--offline", "-q", target], rt))


def _syntax(args: dict, rt) -> str:
    binary = _bin("ansible-playbook")
    if binary is None:
        return "ERROR: ansible-playbook not installed (pip install ansible-core)"
    playbook = str(args.get("playbook") or "")
    if not playbook:
        return "ERROR: playbook argument required"
    argv = [binary, "--syntax-check", playbook]
    inventory = args.get("inventory")
    if inventory:
        argv += ["-i", str(inventory)]
    return _fmt(_run(argv, rt))


def _vault_password_file() -> str | None:
    path = os.environ.get("ANSIBLE_VAULT_PASSWORD_FILE")
    if path:
        resolved = Path(path).resolve()
        if resolved.exists():
            return str(resolved)
    return None


def _vault_encrypt(args: dict, rt) -> str:
    binary = _bin("ansible-vault")
    if binary is None:
        return "ERROR: ansible-vault not installed (pip install ansible-core)"
    pwfile = _vault_password_file()
    if pwfile is None:
        return ("ERROR: ANSIBLE_VAULT_PASSWORD_FILE is not set or missing. "
                "Create a chmod-600 password file and export its path; "
                "passwords are never passed as tool arguments.")
    content = str(args.get("content") or "")
    name = str(args.get("name") or "secret")
    # env var + flag would register two "default" vault-ids -> ansible refuses
    # with "specify --encrypt-vault-id"; pass the file via the flag only.
    env = {k: v for k, v in os.environ.items() if k != "ANSIBLE_VAULT_PASSWORD_FILE"}
    proc = subprocess.run(
        [binary, "encrypt_string", "--stdin-name", name,
         "--vault-password-file", pwfile],
        input=content, cwd=str(rt.workdir), capture_output=True, text=True,
        timeout=60, env=env)
    if proc.returncode != 0:
        return (f"ERROR: vault encrypt failed (exit {proc.returncode}): "
                f"{(proc.stderr or '').strip()[-400:]}")
    return proc.stdout.strip()


def _vault_decrypt(args: dict, rt) -> str:
    binary = _bin("ansible-vault")
    if binary is None:
        return "ERROR: ansible-vault not installed"
    pwfile = _vault_password_file()
    if pwfile is None:
        return "ERROR: ANSIBLE_VAULT_PASSWORD_FILE is not set or missing"
    path = str(args.get("path") or "")
    env = {k: v for k, v in os.environ.items() if k != "ANSIBLE_VAULT_PASSWORD_FILE"}
    proc = subprocess.run([binary, "decrypt", "--vault-password-file", pwfile, path],
                          cwd=str(rt.workdir), capture_output=True, text=True,
                          timeout=60, env=env)
    if proc.returncode != 0:
        return f"ERROR: vault decrypt failed (exit {proc.returncode})"
    return f"decrypted {path}"


def ansible_specs() -> list[ToolSpec]:
    return [
        ToolSpec("ansible_lint", "Run ansible-lint (offline) on a path.",
                 {"type": "object", "properties": {"path": {"type": "string"}}},
                 _lint, tags=("ansible",)),
        ToolSpec("ansible_syntax_check",
                 "ansible-playbook --syntax-check on a candidate playbook.",
                 {"type": "object",
                  "properties": {"playbook": {"type": "string"},
                                 "inventory": {"type": "string"}},
                  "required": ["playbook"]}, _syntax, tags=("ansible",)),
    ]


def vault_specs() -> list[ToolSpec]:
    return [
        ToolSpec("vault_encrypt_string",
                 "Encrypt a secret with Ansible Vault; returns the "
                 "!vault-encrypted block. Password comes from "
                 "ANSIBLE_VAULT_PASSWORD_FILE only.",
                 {"type": "object",
                  "properties": {"content": {"type": "string"},
                                 "name": {"type": "string"}},
                  "required": ["content", "name"]},
                 _vault_encrypt, tags=("vault",)),
        ToolSpec("vault_decrypt_file", "Decrypt a vault-encrypted file in place.",
                 {"type": "object", "properties": {"path": {"type": "string"}},
                  "required": ["path"]}, _vault_decrypt, tags=("vault",)),
    ]