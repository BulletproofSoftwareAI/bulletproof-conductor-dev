# Installation — bulletproof-conductor-dev

## Prerequisites

- **[Claude Code](https://claude.com/claude-code)** — this is a Claude Code plugin.
- **[`conductor-kernel`](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-kernel) 0.7.2 or a later 0.7.x** — the required orchestration engine. conductor-dev declares it in `.claude-plugin/plugin.json` (`dependencies`, `^0.7.2`) and will not load without it; it references kernel agents and skills as `conductor-kernel:<name>`.
- **POSIX shell + `jq`** — the hooks are bash and use `jq`. Present on macOS and Linux by default (install `jq` if missing).
- **Python 3** — for the schema-validation and helper scripts (standard library only at runtime). The state-write hook uses `jsonschema` for schema validation when it is installed and otherwise falls back to a jq required-field check. The test suite additionally uses `pyyaml` and `jsonschema`.

There is **no `npm install` / `pip install` step** for the plugin itself — it ships no third-party runtime dependencies (see [SBOM.md](SBOM.md)).

Optional services and tools (Code Hardener, `agy`) and every environment variable are described in [CONFIGURATION.md](CONFIGURATION.md).

## Marketplace install

**Recommended — the umbrella `bulletproof` marketplace.** In Claude Code:

```
/plugin marketplace add BulletproofSoftwareAI/bulletproof-marketplace
/plugin install conductor-dev@bulletproof
```

Without an SSH key for GitHub, set `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` before you start Claude Code: the install and its lookup of the kernel's versions then use HTTPS.

The `conductor-kernel` dependency in `.claude-plugin/plugin.json` names no marketplace, so Claude Code resolves it in the marketplace conductor-dev came from and installs it automatically; the install reports `+ 1 dependency: conductor-kernel`. No separate kernel install is needed.

**Alternative — this repository's own marketplace** (named `conductor-dev`, listing conductor-dev and conductor-kernel). It also pulls the kernel automatically:

```
/plugin marketplace add BulletproofSoftwareAI/bulletproof-conductor-dev
/plugin install conductor-dev@conductor-dev
```

The text after `@` is the marketplace name (`bulletproof` or `conductor-dev`), not the repository name. Use one route: the kernel's id is `conductor-kernel@bulletproof` on the first and `conductor-kernel@conductor-dev` on the second. The `^0.7.2` constraint resolves against `conductor-kernel--v<version>` git tags on the kernel repository.

## Updates

`.claude-plugin/plugin.json` `version` is the single version source; Claude Code refreshes an installed plugin only when it changes. Take an update with:

```bash
claude plugin update conductor-dev@bulletproof      # umbrella route
claude plugin update conductor-dev@conductor-dev    # per-repo route
```

then run `/reload-plugins` in any open session.

Read [CHANGELOG.md](../CHANGELOG.md) before upgrading across a minor version: it lists the configuration a release expects you to change. Upgrade `conductor-kernel` and `conductor-dev` together — 1.13.1 needs kernel 0.7.2 or a later 0.7.x (1.13.0 needed 0.7.0 or a later 0.7.x; 1.12.0, 1.11.1, 1.11.0, 1.10.1 and 1.10.0 needed 0.6.0 or a later 0.6.x; 1.9.0 needed 0.5.0 or a later 0.5.x; 1.8.0 needed 0.4.0 or a later 0.4.x; 1.7.0 needed 0.3.0 or a later 0.3.x; 1.6.x and 1.5.0 needed 0.2.17 or a later 0.2.x; 1.4.x needed 0.2.16; 1.3.2 and 1.3.1 needed 0.2.15; 1.3.0 needed 0.2.14 or later; 1.2.x needed 0.2.x).

## Local development

Load both checkouts for one session without installing them:

```bash
git clone https://github.com/BulletproofSoftwareAI/bulletproof-conductor-kernel.git conductor-kernel
git clone https://github.com/BulletproofSoftwareAI/bulletproof-conductor-dev.git conductor-dev
claude --plugin-dir ./conductor-kernel --plugin-dir ./conductor-dev
```

Loading `conductor-dev` alone leaves it disabled with `Dependency "conductor-kernel" is not installed` — pass both directories.

## Verify the install

Run the bundled local CI mirror from the repo root:

```bash
bash tests/validate-plugin.sh
```

It checks:

- `shellcheck` on every hook script
- JSON Schema Draft 2020-12 validity of `schemas/conductor-state.schema.json`
- Agent frontmatter completeness (`name` + `description` + `model`) and filename/name match
- Agent registry consistency — always reports SKIP here (the registry lives in conductor-kernel), as does the skill-reference check (no `skills/` in this plugin)
- Hook runtime smoke tests (including `tests/test-hook-injection.sh`)
- Secrets scan (`gitleaks`)
- Plugin manifest sanity: required fields, plugin/marketplace version agreement, a CHANGELOG entry for the version, and `claude plugin validate`
- Unit suites: quoted-secret redaction, the Code Hardener preflight and API-key requests, and the least-privilege agent `tools:` gate

CI (`.github/workflows/validate.yml`) runs per-check equivalents of most of these, not the script itself; see the README's Validation section.

Then, inside a Claude Code session, confirm the command resolves:

```
/conductor-dev:conduct status
```

With no active workflow this reports "no workflow active" — confirming the plugin is loaded.

## First run

```
/conductor-dev:conduct new Build a task management API with user authentication
```

The Conductor classifies the request into a tier and begins the tier-appropriate pipeline, creating `conductor-state.json` in your current working directory. See [HOW-TO-USE.md](HOW-TO-USE.md) for the full command surface.

## Uninstall

`claude plugin uninstall conductor-dev@bulletproof` (and `conductor-kernel@bulletproof` if nothing else needs it; `claude plugin prune` removes auto-installed dependencies nothing needs). On the per-repo route the ids are `conductor-dev@conductor-dev` and `conductor-kernel@conductor-dev`. Delete any per-project `conductor-state.json` and `BRD-tracker.json` if you no longer need the audit trail.

---

Apache-2.0 © 2026 bulletproofsoftware-ai. See [LICENSE](../LICENSE) and [NOTICE](../NOTICE).
