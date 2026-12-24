# Agent instructions for HomeSentinel v2

- Read `docs/prd/PRD-v1.md` and the relevant component PRD before changing anything; the technical spec owns names (paths, tables, events, Keychain items).
- Work comes from the work breakdown in the technical spec: one work unit is one GitHub issue and one pull request, and CI must pass.
- Work only inside this repository. HomeSentinel v1 (https://github.com/kennylhilljr/homesentinel) is read-only: never edit it, never open its live database file, never read its `.env` or key file except through `hs migrate` on the owner's Mac.
- This repository is public. Never print, log, commit or put in fixtures any secret, cookie, token or password, or any real name, address, MAC or host name from the owner's network. Use the fakes, sanitized fixtures and documentation addresses (192.0.2.0/24).
- Every change needs tests; acceptance test ids are in `docs/test-plan/`.
- Never renumber or reuse a requirement id, work unit id or acceptance test id. A removed one keeps a one-line reserved entry.
- Documents are edited in place through pull requests. Keep the file names and update every document that a change affects in the same pull request.
- Do not use em dashes or en dashes in prose.
