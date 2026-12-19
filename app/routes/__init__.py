from flask import Flask


def register_blueprints(app: Flask) -> None:
    from .broker_accounts import bp as broker_accounts_bp
    from .commissions import bp as commissions_bp
    from .copy_links import bp as copy_links_bp
    from .health import bp as health_bp
    from .trades import bp as trades_bp
    from .users import bp as users_bp

    for blueprint in (health_bp, users_bp, broker_accounts_bp, trades_bp, commissions_bp,
                      copy_links_bp):
        app.register_blueprint(blueprint)

    if app.config["MT5_MODE"] == "mock":
        # Trading by hand on the simulated terminal, to demonstrate the copier.
        from .simulator import bp as simulator_bp

        app.register_blueprint(simulator_bp)
