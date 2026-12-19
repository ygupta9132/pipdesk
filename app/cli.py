"""Flask CLI commands: `flask --app run <command>`."""

from __future__ import annotations

import json

import click
from flask import Flask

from .extensions import db


def register_cli(app: Flask) -> None:
    @app.cli.command("sync-trades")
    def sync_trades():
        """Sync every active account from MT5 once, then calculate commissions."""
        from .workers.sync_worker import SyncWorker

        click.echo(json.dumps(SyncWorker(app, 0).run_once(), indent=2))

    @app.cli.command("copy-trades")
    def copy_trades():
        """Run the trade copier once over every copy link (live mode)."""
        from .workers.copier_worker import CopierWorker

        if app.config["MT5_MODE"] == "mock":
            # The simulated terminal lives inside the server process. This process
            # would see empty accounts and wrongly mark every open copy as closed.
            raise click.ClickException(
                "In mock mode the copier runs inside the server (python run.py), or via "
                "POST /api/copy-links/<id>/run. This command is for live mode.")
        click.echo(json.dumps(CopierWorker(app, 0).run_once(), indent=2))

    @app.cli.command("calculate-commissions")
    def calculate():
        """Charge every trade that has no commission yet."""
        from .services.commission_service import calculate_commissions

        click.echo(f"Created {len(calculate_commissions())} commission(s).")

    @app.cli.command("create-tables")
    def create_tables():
        """Create the tables directly, without migrations (quick local start only)."""
        db.create_all()
        click.echo("Tables created.")

    @app.cli.command("seed-demo")
    def seed_demo():
        """Add a demo user with one broker account (useful in MT5_MODE=mock)."""
        from .services.broker_account_service import add_broker_account
        from .services.user_service import create_user
        from .utils.validation import BrokerAccountCreate, UserCreate

        user = create_user(UserCreate(name="Demo Trader", email="demo.trader@example.com"))
        account = add_broker_account(
            user.id, BrokerAccountCreate(login=5012345, password="demo-password", server="Demo-Server")
        )
        click.echo(f"Created user {user.id} with broker account {account.id}.")
