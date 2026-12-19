"""API errors and the handlers that turn every failure into the same JSON shape.

Every error response looks like:

    {"error": {"code": "not_found", "message": "User 7 not found", "details": [...]}}

Clients branch on `code`; `message` is for people. Stack traces and SQL never
reach the client: unexpected errors are logged and answered with a generic 500.
"""

from __future__ import annotations

import logging

from flask import Flask, jsonify
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from ..extensions import db

log = logging.getLogger(__name__)


class ApiError(Exception):
    status = 500
    code = "internal_error"

    def __init__(self, message: str, *, details: list | None = None,
                 status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.message = message
        self.details = details
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code


class BadRequest(ApiError):
    status = 400
    code = "bad_request"


class NotFound(ApiError):
    status = 404
    code = "not_found"


class Conflict(ApiError):
    status = 409
    code = "conflict"


class ValidationFailed(ApiError):
    status = 422
    code = "validation_failed"


def error_response(status: int, code: str, message: str, details: list | None = None):
    body = {"error": {"code": code, "message": message}}
    if details:
        body["error"]["details"] = details
    return jsonify(body), status


def register_error_handlers(app: Flask) -> None:
    from ..services.mt5.base import Mt5Error, Mt5LoginFailed, Mt5Unavailable

    @app.errorhandler(ApiError)
    def handle_api_error(exc: ApiError):
        return error_response(exc.status, exc.code, exc.message, exc.details)

    @app.errorhandler(Mt5Unavailable)
    def handle_mt5_unavailable(exc: Mt5Unavailable):
        db.session.rollback()
        log.warning("MT5 unavailable: %s", exc)
        return error_response(503, "mt5_unavailable", str(exc))

    @app.errorhandler(Mt5LoginFailed)
    def handle_mt5_login_failed(exc: Mt5LoginFailed):
        db.session.rollback()
        return error_response(502, "mt5_login_failed", str(exc))

    @app.errorhandler(Mt5Error)
    def handle_mt5_error(exc: Mt5Error):
        db.session.rollback()
        log.warning("MT5 error: %s", exc)
        return error_response(502, "mt5_error", str(exc))

    @app.errorhandler(IntegrityError)
    def handle_integrity_error(exc: IntegrityError):
        db.session.rollback()
        log.info("Integrity error: %s", exc.orig)
        return error_response(409, "conflict", "The request conflicts with existing data.")

    @app.errorhandler(HTTPException)
    def handle_http_exception(exc: HTTPException):
        code = (exc.name or "error").lower().replace(" ", "_")
        return error_response(exc.code or 500, code, exc.description or exc.name)

    @app.errorhandler(Exception)
    def handle_unexpected(exc: Exception):
        db.session.rollback()
        log.exception("Unhandled error")
        return error_response(500, "internal_error", "Something went wrong on our side.")
