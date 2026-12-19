"""Entry point: python run.py

Loads .env, builds the app, starts the background loops (market feed and sync
worker) and serves HTTP plus WebSockets on one port.
"""

import os

from dotenv import load_dotenv

load_dotenv()  # before importing the app, whose config reads the environment

from app import create_app  # noqa: E402
from app.extensions import socketio  # noqa: E402
from app.workers import start_background_workers  # noqa: E402

app = create_app()

if __name__ == "__main__":
    if app.config["ENABLE_BACKGROUND_WORKERS"]:
        start_background_workers(app)
    socketio.run(
        app,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        # The reloader would start a second copy of the background loops.
        use_reloader=False,
        # Flask-SocketIO's threading mode serves through Werkzeug. Fine for this
        # assignment; see the README for running it behind a production server.
        allow_unsafe_werkzeug=True,
    )
