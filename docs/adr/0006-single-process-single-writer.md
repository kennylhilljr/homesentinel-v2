# ADR 0006: One service process and one database writer

- **Status:** Accepted
- **Date:** 2026-10-18

## Context

SQLite in WAL mode allows one writer at a time. Several processes writing the same database risk lock errors and damage after an abrupt stop. A separate frontend server would also be a second service to install, monitor and secure.

## Decision

- One launchd user agent runs one Python process that serves the API and the built UI and runs all scheduled jobs.
- All database writes go through a single writer task (a queue); reads use separate read-only connections.
- A lock file prevents a second instance from starting; the CLI talks to the running service over its local API for anything that writes, and opens the database read-only otherwise.
- On start: `PRAGMA integrity_check` (quick), WAL checkpoint, and refusal to start on corruption with instructions to restore.

## Consequences

- No write contention or multi-process WAL hazards.
- Long jobs must not block the writer; they compute first and submit small write batches.
