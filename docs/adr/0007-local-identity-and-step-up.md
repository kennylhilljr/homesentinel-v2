# ADR 0007: Local identity and step-up

- **Status:** Accepted
- **Date:** 2026-10-18

## Context

v2 listens only on `127.0.0.1` and reaches the overlay network through `tailscale serve`, which adds identity headers such as `Tailscale-User-Login` (ADR 0002). Any process on this Mac can open a loopback connection and set the same headers, including an agent that was given only the MCP server. If the service trusted those headers from any loopback peer, such a process could act as the owner in the UI and prepare and confirm a mesh reboot or a restore of an old backup.

The earlier drafts also disagreed on step-up: one required passkeys and Touch ID, the other only a PIN. Processes that run as the owner's user (agents included) can read the CLI token from the Keychain, so a confirmation that needs only the CLI token or the UI headers is not an approval by the owner.

## Decision

1. **Identity headers only from the Tailscale daemon.** `tailscale serve` targets a Unix socket in `$HS_HOME/run/` (a 0700 directory) when the installed Tailscale supports Unix socket targets; a TCP listener on `127.0.0.1:8766` is the fallback. In both cases the server resolves the connecting peer process (macOS: the peer PID from `LOCAL_PEERPID` for the Unix socket; for TCP, the process that owns the peer's port) and accepts identity headers only when that process is the Tailscale daemon, checked by executable path and code signature. Otherwise the headers are ignored and the request is unauthenticated.
2. **Same-user processes approve nothing.** Processes running as the owner's user, including agents, are not trusted to approve anything. Therefore every `disruptive` and every `security` action needs the security PIN at confirmation time, in every channel (UI and CLI).
3. **Step-up for security actions.** A `security` action additionally needs a fresh step-up: the PIN re-entered for that action within the last 60 seconds plus the target name typed by the owner. A step-up is valid for one action and is never cached or reused. In v2.0 the step-up is submitted with the confirmation itself.
4. **PIN storage and lockout.** The PIN is stored only as a salted slow hash (scrypt or argon2) in the Keychain item `platform/security_pin`. Five wrong PINs lock all PIN confirmations for 15 minutes and raise the alert `pin_lockout`.
5. **Credentials are security class.** Setting or changing any credential needs the PIN plus step-up. The one exception is the first credential entry: an interactive `hs migrate credentials` on the Mac while no PIN exists yet, after which setting a PIN is the required next step (platform PRD FR-28.9).
6. **MCP never confirms.** The MCP server can never confirm anything and never offers `security` actions; it can only create pending requests that the owner approves in the UI or CLI.
7. **Later improvements.** Passkeys (WebAuthn over the ts.net HTTPS name) and Touch ID may later replace typing the PIN. They are optional and not required for v2.0; an assertion obtained separately from the confirmation would then be valid for 60 seconds and one action.

## Consequences

- An agent with shell access can still read the CLI token and perform `safe write` actions and create requests, but it cannot confirm a disruptive or security action without the PIN, and it cannot pose as the owner on the proxy listener.
- Every disruptive confirmation costs one PIN entry. This is deliberate: disruptive actions are rare (node reboot, Wi-Fi changes, restore, migration cutover and rollback).
- There is no exception for migration: `hs migrate cutover`, `hs migrate rollback`, the rollback rehearsal and the supervised Deco check are disruptive and need the PIN. A PIN lockout can therefore delay a rollback by up to 15 minutes; v1 keeps running until cutover, and the migration runbook says to check the PIN before cutover.
- The PIN hash is a Keychain item that same-user processes can read through `/usr/bin/security`, so a short numeric PIN can be brute-forced offline. The slow hash raises the cost; a PIN longer than the 6-digit minimum is recommended. This residual risk is accepted for v2.0; passkeys or Touch ID remove it.
- The service needs a peer-verification step on every proxied connection; the result is cached per connection.
- If the Tailscale daemon is replaced or moved, the stored path and signature must be refreshed by `hs service install`; until then UI access fails closed.
