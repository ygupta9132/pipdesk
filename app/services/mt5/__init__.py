"""Choose the MT5 client from MT5_MODE, and hand it out to the rest of the app."""

from __future__ import annotations

from flask import current_app

from .base import Mt5Client


def build_mt5_client(config) -> Mt5Client:
    mode = config["MT5_MODE"]
    if mode == "mock":
        from .fake import FakeMt5Client

        return FakeMt5Client()
    if mode == "live":
        from .real import RealMt5Client

        return RealMt5Client(terminal_path=config["MT5_TERMINAL_PATH"],
                             timeout_ms=config["MT5_TIMEOUT_MS"])
    raise ValueError(f"Unknown MT5_MODE {mode!r}")


def get_mt5_client() -> Mt5Client:
    return current_app.extensions["mt5_client"]
