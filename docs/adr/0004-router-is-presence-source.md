# ADR 0004: The gateway router is the source of truth for presence

- **Status:** Accepted
- **Date:** 2026-10-18

## Context

Presence can be read from ARP scans on the Mac, DHCP lease files, Deco client lists, or the gateway router's neighbor table and DHCP leases over SSH. v1 uses the router as its main source, because it is the most complete and least noisy of these, but it also marks a device online when only the Deco data shows it.

## Decision

- Presence comes from the gateway router (OpenWrt): neighbor table states and DHCP leases, read over SSH with key authentication and a pinned host key.
- A DHCP lease alone is never presence evidence; leases supply hostname and IP only. v2.0 uses IPv4 neighbor entries only.
- ARP scanning from the Mac is a fallback used only when the router is unreachable, and its results are labelled as fallback evidence. Fallback never produces absent evidence: an `(incomplete)` ARP entry is no evidence.
- Mesh (Deco) client lists enrich records (node, names, MACs) but never create or remove presence on their own.

## Consequences

- Presence accuracy depends on router SSH access; the router adapter's health is surfaced prominently.
- When the Mac is away from home the app reports "away" rather than marking devices offline.
