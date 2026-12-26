# HomeSentinel v2

A private monitor for a home network: which devices are present, how the mesh Wi-Fi and the 5G uplink are doing, and whether device names agree between HomeSentinel and the Deco mesh, with a few safe, audited controls.

v2 is a rebuild of [HomeSentinel v1](https://github.com/kennylhilljr/homesentinel). It keeps what works, listens only on the local machine, authenticates every request, keeps secrets in the macOS Keychain, and migrates the v1 data and the credentials v2 uses with nothing to re-enter.

**Status:** planning complete. Foreman, an autonomous coding system, builds v2 from the work breakdown in the technical spec: each work unit becomes a GitHub issue and one pull request, checked by CI.

## Documents

| Document | What it covers |
|---|---|
| [PRD v1](docs/prd/PRD-v1.md) | goals, scope (including scope changes 1 and 2), requirements, milestones, open decisions |
| [Component PRDs](docs/prd/components/) | presence, events and alerts, mesh Wi-Fi, cellular (with the optional HiBoost section), name sync, insights, platform, dashboard UI, migration |
| [Technical spec v1](docs/spec/SPEC-v1.md) | architecture, data model, API, adapters, security, CLI, MCP, work breakdown |
| [Migration spec v1](docs/migration/MIGRATION-SPEC-v1.md) | moving data and credentials from v1, parallel run, cutover, rollback |
| [Acceptance test plan v1](docs/test-plan/TEST-PLAN-v1.md) | every acceptance test, traced to requirements |
| [ADRs](docs/adr/) | accepted architecture decisions |

## Development

Install the pre-commit hook once in each clone. It refuses a commit that would add a secret, a private address or a real MAC address:

```bash
git config core.hooksPath tools/hooks
```

CI runs the same scan over the whole repository: `uv run python tools/scan_secrets.py .`. A finding names the file, the line and the rule, and never shows the value. Tests that need such a value build it at run time.

Tests replay sanitized exchanges from [`fixtures/`](fixtures/README.md). `bash tools/ci.sh` runs every check.

The UI is in `web/`. The service serves a built copy, so build it before you start the service; it needs no Node after that:

```bash
npm --prefix web ci && npm --prefix web run build && uv run python tools/build_web.py
```

## Principles

- Nothing listens on the internet. Remote access is over a private overlay network only.
- Every control is explicit, confirmed and audited; disruptive ones need more.
- Integrations report their own health and can never lock an account by retrying.
- Documents are edited in place through pull requests; git keeps the history.
