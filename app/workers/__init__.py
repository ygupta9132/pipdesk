"""Start the long-running background tasks: the market feed, the sync worker and the copier."""

from __future__ import annotations

import threading

from flask import Flask

from ..extensions import socketio
from .copier_worker import CopierWorker
from .sync_worker import SyncWorker


def start_background_workers(app: Flask) -> threading.Event:
    """Start the loops and return the event that stops them.

    Called from run.py only, never from create_app, so that `flask db upgrade`
    and the tests do not start background threads.
    """
    stop = threading.Event()
    feed = app.extensions["market_feed"]
    socketio.start_background_task(feed.run, stop)
    socketio.start_background_task(SyncWorker(app, app.config["SYNC_INTERVAL_SECONDS"]).run, stop)
    if app.config["COPIER_ENABLED"]:
        socketio.start_background_task(CopierWorker(app, app.config["COPIER_INTERVAL_SECONDS"]).run, stop)
    return stop
