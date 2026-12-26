# Fixtures

Recorded or synthesized exchanges with the devices and services that HomeSentinel reads. Tests replay them, so no test needs the real network. This repository is public: nothing real may be in this folder (spec section 4.6).

## Files

`<integration>/<scenario>/NNN-<operation>.json` holds one exchange. `NNN` is its place in the session, from `001`.

```json
{
  "meta": {
    "integration": "router",
    "operation": "leases_read",
    "recorded_at": "2026-01-01T00:00:00.000Z",
    "adapter_version": "2.0.0",
    "firmware": null
  },
  "request": {"command": "leases_read", "params": {}},
  "response": {"exit_status": 0, "stdout": "", "stderr": ""}
}
```

| Part | HTTP exchange | SSH exchange |
|---|---|---|
| `request` | `method`, `path`, `query` (each name with a list of values), `headers`, and a body | `command` (the template id), `params` |
| `response` | `status`, `headers`, and a body | `exit_status`, `stdout`, `stderr` |

A body is one of `json`, `form` (names and values) or `text`, and is absent when it was empty. Host names and the headers of the transfer itself are not recorded.

Two more keys of `meta` are optional:

- `macs`: the pseudonyms of the MAC addresses in this file. A pseudonym keeps the vendor part of the real address, so the secret scanner cannot tell the two apart. The recorder lists the ones it made, and the scanner reports every other address. The list counts only in a complete recorded exchange, with the keys and types of the table above, at the place described above, not in any other JSON file and not in a synthesized one.
- `synthesized`: `true` when the file was written by hand or derived, and not recorded. Such a file proves nothing about a real device. Use invented addresses in it, such as `02:00:00:00:00:01`.

Golden sets of the detectors (`insights/`) and the inputs of the migration tests (`v1/`) have their own formats.

## What the sanitizer replaces

| In the recording | In the file |
|---|---|
| secrets read in the session, in every encoding; fields such as passwords, tokens, cookies and serial numbers | `REDACTED` |
| a MAC address | the same vendor part and three derived octets |
| an address in `site.subnet` | the same host part in `10.77.0.0/24`; the gateway is `10.77.0.1` |
| a public IPv4 address, another private one, any IPv6 address | `203.0.113.x`, `198.51.100.x`, `2001:db8::x` |
| names of devices, networks and accounts, cell identities | `host-01`, `ssid-1`, `user-1` or `user@example.invalid`, `cell-1`; a number stays a number |

A value has one replacement within a recording. The numbers of placeholders can differ between two recordings.

A name of one or two characters is replaced where it is a whole value or a whole part of a path, but not inside other text, so look for such names yourself. A name of digits only is replaced in fields for names, in paths and, from three digits on, in text. As a key it is refused like any other name; if it is an index of the protocol, declare it in `fields`.

A device can be called like a word of the protocol. Its name is replaced everywhere, also in paths and file names, except where the adapter module declares the word in `LAYOUT`:

```python
LAYOUT = Layout(
    routes=("/devices/{hostname}",),  # `devices` stays, the other part is a host name
    fields=frozenset({"device-status"}),  # a field in JSON, a form or a query
    maps_by_name=frozenset({"neighbors"}),  # an object with names of devices as its keys
)
```

A command or a route in `maps_by_name` says that the whole answer is such an object; the request is sanitized as usual. The names of headers and of command parameters always stay. If any other key is also the name of a device, nothing is saved until `LAYOUT` says what the key is.

A part of a path becomes `REDACTED` as a whole if a registered secret goes on in the next part, or has some of the fixed text of the route in it, or if the route fits the part in more than one way. The same happens to the parts of a device name with a slash where it cannot be replaced as one. The slashes stay, so that a replay finds the path. If a route such as `/{hostname}-{a}` fits in more than one way and one of its values is a name, nothing is saved. Nor is anything saved if a name in a path overlaps a registered secret and is not the same text, because a copy of the name elsewhere would not be recognized.

## Recording

Only on the owner's Mac, with the service stopped, and never in CI:

```bash
uv run python tools/record_fixtures.py <integration> --scenario <name>
```

A scenario that changes a device is refused in shadow mode. The command logs in to the real device within the login budget of the service. The files are written only after all of them are sanitized and scanned. Read every file before you commit it: the sanitizer knows names and shapes, not meaning, so a new kind of output can need a new rule in `src/homesentinel/adapters/fixtures.py`.

Check the folder at any time:

```bash
uv run python tools/scan_secrets.py fixtures
```
