"""GitHub Actions workflow generation (Jinja2, strict undefined).

Two verification pipelines, both containerized and both ending at a PR that a
human merges:

* deploy-verify   – ansible-lint -> syntax check -> docker-compose deployment
                    -> idempotency (second run must report changed=0)
                    -> regression -> fault injection (kill / network partition);
* security-fix-verify – dependency install + conflict check -> build -> tests.

Vault password flows exclusively from GitHub Actions Secrets into a tmpfs
password file at runtime; it is never echoed and never committed.
"""

from __future__ import annotations

from jinja2 import Environment, StrictUndefined

_env = Environment(undefined=StrictUndefined, keep_trailing_newline=True)

DEPLOY_VERIFY = """\
name: deploy-verify
on:
  pull_request:
    branches: [main]
  workflow_dispatch:

permissions:
  contents: read

jobs:
  verify:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "{{ python_version }}"

      - name: Install Ansible tooling
        run: pip install ansible-core ansible-lint

      - name: ansible-lint
        run: ansible-lint --offline {{ playbook_dir }}

      - name: Syntax check
        run: ansible-playbook --syntax-check -i {{ inventory }} {{ playbook }}

      - name: Materialize vault password (tmpfs, from Secrets)
        run: |
          install -m 600 /dev/null /dev/shm/vault-pass
          printf '%s' "$VAULT_PASSWORD" > /dev/shm/vault-pass
        env:
          VAULT_PASSWORD: ${{ '{{' }} secrets.ANSIBLE_VAULT_PASSWORD {{ '}}' }}

      - name: Start dependency containers
        run: docker compose -f {{ compose_file }} up -d postgres redis

      - name: Deploy (first run)
        run: |
          ansible-playbook -i {{ inventory }} {{ playbook }} \\
            --vault-password-file /dev/shm/vault-pass | tee deploy-1.log

      - name: Idempotency (second run must be changed=0)
        run: |
          ansible-playbook -i {{ inventory }} {{ playbook }} \\
            --vault-password-file /dev/shm/vault-pass | tee deploy-2.log
          grep -E 'changed=0' deploy-2.log

      - name: Regression smoke
        run: |
          curl -fsS http://localhost:{{ deploy_port }}{{ health_endpoint }}

      - name: Fault injection - process crash
        run: |
          docker compose -f {{ compose_file }} kill -s SIGKILL {{ app_service }} || true
          docker compose -f {{ compose_file }} up -d {{ app_service }}
          sleep 5
          curl -fsS http://localhost:{{ deploy_port }}{{ health_endpoint }}

      - name: Fault injection - network partition
        run: |
          docker network disconnect {{ compose_network }} $(docker compose -f {{ compose_file }} ps -q {{ app_service }}) || true
          sleep 3
          docker network connect {{ compose_network }} $(docker compose -f {{ compose_file }} ps -q {{ app_service }}) || true
          sleep 5
          curl -fsS http://localhost:{{ deploy_port }}{{ health_endpoint }}

      - name: Scrub vault password
        if: always()
        run: rm -f /dev/shm/vault-pass

      - name: Upload verification logs
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: deploy-verify-logs
          path: deploy-*.log
"""

SECURITY_FIX_VERIFY = """\
name: security-fix-verify
on:
  pull_request:
    branches: [main]
  workflow_dispatch:

permissions:
  contents: read

jobs:
  verify:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "{{ python_version }}"

      - name: Dependency resolution / conflict check
        run: |
          pip install --upgrade pip
          pip install --dry-run -r {{ requirements_file }}

      - name: Install dependencies
        run: pip install -r {{ requirements_file }}

      - name: Known-vulnerability audit
        run: |
          pip install pip-audit
          pip-audit -r {{ requirements_file }} --strict || \\
            echo "::warning::pip-audit findings require human review"

      - name: Build / import check
        run: python -c "import {{ app_module }}"

      - name: Regression tests
        run: |
          pip install pytest
          pytest -q {{ test_path }}
"""


def render_deploy_verify(vars: dict) -> str:
    defaults = {
        "python_version": "3.12",
        "playbook_dir": "deploy",
        "playbook": "deploy/site.yml",
        "inventory": "deploy/inventory.ini",
        "compose_file": "deploy/docker-compose.yml",
        "compose_network": "deploy_default",
        "app_service": "app",
        "deploy_port": 8000,
        "health_endpoint": "/health",
    }
    return _env.from_string(DEPLOY_VERIFY).render(**{**defaults, **vars})


def render_security_fix_verify(vars: dict) -> str:
    defaults = {
        "python_version": "3.12",
        "requirements_file": "requirements.txt",
        "app_module": "app",
        "test_path": "tests",
    }
    return _env.from_string(SECURITY_FIX_VERIFY).render(**{**defaults, **vars})