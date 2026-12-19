from flask import Flask


def register_blueprints(app: Flask) -> None:
    from .broker_accounts import bp as broker_accounts_bp
    from .commissions import bp as commissions_bp
    from .health import bp as health_bp
    from .trades import bp as trades_bp
    from .users import bp as users_bp

    for blueprint in (health_bp, users_bp, broker_accounts_bp, trades_bp, commissions_bp):
        app.register_blueprint(blueprint)
