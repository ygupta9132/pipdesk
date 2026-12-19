"""Trading CRM: Flask app factory."""

from __future__ import annotations

import logging
from pathlib import Path

from cryptography.fernet import Fernet
from flask import Flask

from .config import Config
from .extensions import db, migrate, socketio

log = logging.getLogger(__name__)


def create_app(config_object: type[Config] | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_object or Config)
    app.json.sort_keys = False

    _configure_logging(app)
    _ensure_encryption_key(app)
    _check_settings(app)

    db.init_app(app)
    migrate.init_app(app, db)

    # Import the Socket.IO handlers BEFORE init_app. Flask-SocketIO queues handlers
    # declared while no server exists and attaches the queue on every init_app.
    # Imported after init_app, they would bind only to the first server ever made.
    from .sockets import events  # noqa: F401

    socketio.init_app(
        app,
        # Threading mode: no eventlet/gevent monkey-patching, which is a risk next to
        # the MetaTrader5 C extension, whose calls block.
        async_mode="threading",
        cors_allowed_origins=app.config["CORS_ALLOWED_ORIGINS"],
        message_queue=app.config["REDIS_URL"],
    )

    from . import models  # noqa: F401  registers the tables
    from .live_data.market_feed import MarketFeed
    from .services.mt5 import build_mt5_client

    client = build_mt5_client(app.config)
    app.extensions["mt5_client"] = client
    app.extensions["market_feed"] = MarketFeed(
        socketio,
        client,
        interval=app.config["MARKET_DATA_INTERVAL_SECONDS"],
        max_symbols=app.config["MAX_SYMBOLS_PER_CLIENT"],
    )

    from .cli import register_cli
    from .routes import register_blueprints
    from .utils.errors import register_error_handlers

    register_error_handlers(app)
    register_blueprints(app)
    register_cli(app)
    return app


def _configure_logging(app: Flask) -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )


def _ensure_encryption_key(app: Flask) -> None:
    """Broker passwords are encrypted at rest, so a key is mandatory.

    Live mode refuses to start without FERNET_KEY. In mock mode a missing key is
    generated ONCE and kept in instance/fernet.key, so the server, the CLI and
    every restart share it. (A fresh key per process would make passwords saved
    by one process unreadable in the next.)
    """
    if app.config.get("FERNET_KEY"):
        return
    if app.config["MT5_MODE"] == "live":
        raise RuntimeError(
            "FERNET_KEY is required in live mode. Generate one with: "
            'python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"'
        )
    if app.config.get("TESTING"):
        app.config["FERNET_KEY"] = Fernet.generate_key().decode()
        return
    app.config["FERNET_KEY"] = _load_or_create_dev_key(Path(app.instance_path) / "fernet.key")
    log.warning("FERNET_KEY is not set: using the development key in instance/fernet.key "
                "(mock mode only).")


def _load_or_create_dev_key(path: Path) -> str:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # "x" fails if another process created it first; then we read theirs.
            with path.open("x", encoding="ascii") as handle:
                handle.write(Fernet.generate_key().decode())
        except FileExistsError:
            pass
    return path.read_text(encoding="ascii").strip()


def _check_settings(app: Flask) -> None:
    if app.config["MT5_MODE"] not in {"mock", "live"}:
        raise RuntimeError("MT5_MODE must be 'mock' or 'live'")
    if app.config["COMMISSION_BASIS"] not in {"per_deal", "opening_only"}:
        raise RuntimeError("COMMISSION_BASIS must be 'per_deal' or 'opening_only'")
    if app.config["COMMISSION_PER_LOT"] < 0:
        raise RuntimeError("COMMISSION_PER_LOT cannot be negative")
    if app.config["COPIER_MAX_ATTEMPTS"] < 1 or app.config["COPIER_INTERVAL_SECONDS"] <= 0:
        raise RuntimeError("COPIER_MAX_ATTEMPTS must be at least 1 and COPIER_INTERVAL_SECONDS above 0")
