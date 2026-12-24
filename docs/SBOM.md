# Software Bill of Materials (SBOM)

## Summary

`bulletproof-conductor-dev` is a **Claude Code plugin**, not a compiled or packaged application. It ships:

- **19 agent definitions** (`agents/*.md`) — Markdown with YAML frontmatter
- **1 slash command** (`commands/conduct.md`)
- **Bash hooks** (`hooks/scripts/*.sh`) plus shared libraries
- **Standard-library-only Python helpers** (`hooks/scripts/lib/*.py`, `scripts/*.py`, `scripts/lib/*.py`, `templates/conductor-prefill.py`); the state-write hook additionally uses `jsonschema` when it happens to be installed
- **Dependency-free JavaScript workflow scripts** (`workflows/*.js`, run via the Claude Code `Workflow` tool)
- **JSON schemas** (`schemas/*.json`) and YAML/JSON reference data

There is **no `package.json`, `requirements.txt`, or `pyproject.toml`** in this repository, and therefore **no third-party runtime dependency tree** to enumerate. This is by design: the plugin runs inside the Claude Code host and relies only on the host runtime, POSIX shell utilities, and the Python standard library.

## Runtime dependencies

**None required.** Zero third-party npm or PyPI packages are installed or vendored. One optional package is used if present: `hooks/scripts/post-state-write.sh` validates the state file with `jsonschema` when `import jsonschema` succeeds, and otherwise falls back to a jq required-field check.

### Python (standard library only)

Every Python helper imports only from the CPython standard library. The main modules:

| Module | Used by | Purpose |
|--------|---------|---------|
| `json`, `os`, `sys`, `re` | all helpers | parsing, IO, path handling |
| `hashlib` | `audit_emitter.py`, `prd-intake.py`, `rc-gate.py`, `hardening-checkpoint.py` | checksums |
| `hmac` | `audit_emitter.py` | audit-event signing |
| `subprocess` | `audit_emitter.py`, `prd-intake.py`, `rc-gate.py`, `hardening-checkpoint.py`, `conductor-prefill.py` | running `git` and other host tools |
| `socket` | `audit_emitter.py` | syslog transport |
| `logging`, `logging.handlers` | `audit_emitter.py` | syslog handler |
| `urllib.request`, `urllib.error` | `audit_emitter.py` | HTTP audit-sink transport |
| `datetime` | `audit_emitter.py` | timestamps |

No external Python package is required at runtime (`jsonschema` is optional, see above).

### JavaScript

`workflows/hardening-loop.js` and `workflows/adversarial-review.js` are executed by the Claude Code `Workflow` tool and use no `require`/`import` of third-party modules.

### Shell

Hooks use POSIX shell plus commonly available utilities (`jq`, `grep`, `sed`, `sha256sum`/`shasum`). These are host-provided, not vendored.

## CI-only dependencies (not shipped)

The GitHub Actions validation workflow (`.github/workflows/validate.yml`) pulls the following at CI time only. They are **not** part of the plugin's runtime footprint:

| Component | Version | License | Purpose |
|-----------|---------|---------|---------|
| `actions/checkout` | v4 | MIT | check out the repo |
| `actions/setup-python` | v5 | MIT | provision Python 3.12 |
| `actions/setup-node` | v7 | MIT | provision Node for the gemini-review job (workflow-script tests) |
| `actions/cache` | v4 | MIT | keep the trivy database for a day |
| `gitleaks` (CLI, release tarball, SHA-256 pinned) | 8.30.1 | MIT | secret scanning |
| `trivy` (CLI, release tarball, SHA-256 pinned) | 0.77.0 | Apache-2.0 | release candidate gate tests |
| `semgrep` (PyPI, with its 66 dependencies hash-pinned in `tests/semgrep-requirements.txt`) | 1.187.0 | LGPL-2.1-or-later | release candidate gate tests |
| `jsonschema`, `check-jsonschema` | latest (pip); `jsonschema` 4.23.0 in the release candidate gate job | MIT | schema validation |
| `pytest` | 8.3.5 | MIT | release candidate gate tests |
| `coverage` | 7.6.12 | Apache-2.0 | release candidate gate tests |
| `pyyaml` | latest (pip) | MIT | frontmatter parsing |
| `shellcheck` | ubuntu-provided | GPL-3.0 | shell linting |

## Base images

**None.** This repository ships no `Dockerfile` and no container image. It is installed from a Claude Code plugin marketplace, or loaded from a checkout with `claude --plugin-dir` (see [INSTALL.md](INSTALL.md)).

## Verification

The absence of a dependency manifest was confirmed against the tracked file list. The independent Code Hardener scan of 2026-07-24 (see [scan/scan-report.md](scan/scan-report.md)) ran `grype` and `syft` and reported **zero vulnerable components**; the only SBOM findings were unresolved-license notices for the three CI-only GitHub Actions, which are not runtime dependencies.

---

Apache-2.0 © 2026 bulletproofsoftware-ai. See [LICENSE](../LICENSE) and [NOTICE](../NOTICE).
