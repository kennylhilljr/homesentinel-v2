# ADR 0003: Secrets live in the macOS Keychain

- **Status:** Accepted
- **Date:** 2026-10-18

## Context

v2 needs vendor passwords, tokens and an SSH key to read its integrations. The service runs on macOS as the logged-in user, so the login Keychain is available to it, and secrets can stay out of the database, its backups and the settings file.

## Decision

- Every secret (passwords, tokens, cookies, API keys, the local CLI and MCP tokens) is a generic password item in the login Keychain under service `homesentinel-v2`, account `<integration>/<field>`.
- The database stores only a reference (`keychain:<integration>/<field>`) and non-secret metadata (username, last verified time, fingerprint of the value).
- The router SSH private key stays a file with mode 0600 (SSH needs a file), referenced by path; its passphrase, if any, is in the Keychain.
- No key file exists in v2. The v1 key file is used once, in memory, by the credential migration command and is never copied.
- Values are never logged, printed, returned by any API, sent to a model or written to fixtures. A redaction layer with planted canary tests enforces this.

## Consequences

- The service must run as the logged-in user (a launchd user agent), because the login Keychain is unlocked only in that session.
- Backups of the database contain no secrets; restoring on a new Mac also needs a Keychain export or re-entry, which the restore runbook covers.
