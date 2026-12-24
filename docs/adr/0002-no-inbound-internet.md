# ADR 0002: No inbound internet exposure

- **Status:** Accepted
- **Date:** 2026-10-18 (revised 2026-12-24, scope change 2)

## Context

The owner does not want any part of the home network reachable from the internet. The dashboard still has to be usable away from home, and HomeSentinel can change device and network settings, so who can reach it matters.

## Decision

1. v2 listens only on `127.0.0.1`. Overlay-network access goes through `tailscale serve`, which terminates TLS and adds identity headers; v2 trusts those headers only on connections whose peer process is verified as the Tailscale daemon ([ADR 0007](0007-local-identity-and-step-up.md)).
2. No tunnels and no Tailscale Funnel.
3. No cloud service calls into the Mac, and v2 runs no component outside the Mac. Outbound calls go only to the integration endpoints named in configuration.

## Consequences

- Remote use needs a device on the owner's overlay network.
- An integration that needs a vendor cloud to call into the home is out of scope. Adding one needs a new ADR.
- A test asserts the listening sockets, and `hs doctor` reports a configured Funnel as a failure.

