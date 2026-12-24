# ADR 0001: v2 is a new repository; v1 stays read-only and runnable

- **Status:** Accepted
- **Date:** 2026-10-18

## Context

HomeSentinel v1 (https://github.com/kennylhilljr/homesentinel) is in daily use. On the Mac it is installed under `~/Library/Application Support/HomeSentinel`, with the database, the credential key and the certificates in its data folder. v2 changes the process model, the data model and the access model, so it is a rebuild and not an upgrade in place.

## Decision

v2 is built in its own public repository, `homesentinel-v2`. No v2 code, docs or tooling is written into the v1 repository or its installation. v2 reads v1 only through:

1. a consistent snapshot copy of the v1 database made by the migration tooling (never the live file), and
2. the v1 credential sources, read once by the credential migration command on the Mac, which writes only to the Keychain.

The migration reads the v1 installation folder above by default; the path is configurable. v1 keeps running until cutover, except for the cutover rehearsal and a short pause if the normal snapshot fails, and stays installed (stopped) for rollback until the owner retires it.

## Consequences

- v2 starts with its own git history. Because the repository is public, no owner data, real network detail or secret is ever committed.
- Two systems run side by side during the parallel run, so v2's polling must not add load that trips vendor rate limits (see the mesh Wi-Fi and cellular PRDs).
- Rollback is "stop v2, start v1"; it needs no data conversion because v1's data is never modified.

