"""The built UI. M0-15 serves it from here; until then nothing is mounted."""

from fastapi import FastAPI


def mount_ui(app: FastAPI) -> None:
    """Add the routes of the UI, after every API route."""
