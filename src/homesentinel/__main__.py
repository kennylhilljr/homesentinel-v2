"""``python -m homesentinel serve`` (spec 3.1). launchd starts the service this way."""

from __future__ import annotations

import sys

from homesentinel.version import check_python_version


def main(argv: list[str] | None = None) -> int:
    """Run a command and return its exit code."""
    # Before every other import, which may need the pinned version (NFR-9.61).
    check_python_version()

    import argparse
    import asyncio
    import logging
    import os
    from pathlib import Path

    from homesentinel.runtime.lifecycle import EXIT_CANTCREAT, Options, run_service
    from homesentinel.runtime.logging import configure_logging, install_exception_hooks
    from homesentinel.secrets.redact import Redactor

    parser = argparse.ArgumentParser(prog="python -m homesentinel")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="run the service")
    serve.add_argument("--adapters", choices=("real", "fake"), help="replaces runtime.adapters")
    serve.add_argument("--scenario", help="the scenario of the fake adapters")
    arguments = parser.parse_args(argv)

    redactor = Redactor()
    install_exception_hooks(redactor)
    os.umask(0o077)
    home = Path(os.environ.get("HOME") or Path.home())
    try:
        configure_logging(home / "Library/Logs/HomeSentinel-v2/homesentinel.log", redactor)
    except OSError as error:
        print(f"homesentinel: cannot open the log file: {error.strerror}", file=sys.stderr)
        return EXIT_CANTCREAT
    options = Options(adapters=arguments.adapters, scenario=arguments.scenario)
    try:
        return asyncio.run(run_service(options, redactor))
    finally:
        logging.shutdown()


if __name__ == "__main__":
    sys.exit(main())
