# ADR 0005: One adapter contract with budgets, backoff and circuit breakers

- **Status:** Accepted
- **Date:** 2026-10-18

## Context

Each integration has its own session model, rate limits and failure modes. Some vendors lock an account after repeated failed logins. Without one contract, every integration would handle retries and failures in its own way, and a failure in one could show up as a broken page somewhere else.

## Decision

Every integration is an adapter implementing one contract:

- `capabilities()`: which reads and writes it supports on the current device and firmware;
- `health()`: state, last success, last error (redacted), consecutive failures;
- a **login budget** (attempts per hour) and a **request budget**, enforced by the shared runtime, not by the adapter;
- exponential backoff with jitter, and a **circuit breaker** that opens after repeated failures and stays open (with an alert) when the failure is authentication;
- writes are **verified by read-back**; a write that cannot be confirmed reports `unverified`, never success;
- a **fake** and **recorded, sanitized fixtures** for tests.

## Consequences

- Account lockouts become impossible by construction (the budget refuses the next login).
- Adding an integration means implementing the contract plus fixtures; the UI and alerts work without extra code.
