"""Request schemas (pydantic) and helpers that turn bad input into a 400 or 422."""

from __future__ import annotations

from typing import TypeVar

from flask import request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, ValidationError

from .errors import BadRequest, ValidationFailed

S = TypeVar("S", bound=BaseModel)


class Schema(BaseModel):
    # Unknown fields are rejected rather than silently ignored, so a typo in a
    # client's field name is reported instead of being lost.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class UserCreate(Schema):
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr


class BrokerAccountCreate(Schema):
    login: int = Field(gt=0, description="MT5 account number")
    password: str = Field(min_length=1, max_length=128)
    server: str = Field(min_length=1, max_length=120, description="e.g. MetaQuotes-Demo")


class CommissionCalculate(Schema):
    broker_account_id: int | None = Field(default=None, gt=0)


class Pagination(Schema):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class TradeQuery(Pagination):
    broker_account_id: int | None = Field(default=None, gt=0)
    symbol: str | None = Field(default=None, min_length=1, max_length=32)


class CommissionQuery(Pagination):
    user_id: int | None = Field(default=None, gt=0)
    broker_account_id: int | None = Field(default=None, gt=0)


def _details(exc: ValidationError) -> list[dict]:
    return [
        {"field": ".".join(str(part) for part in err["loc"]) or "body", "message": err["msg"]}
        for err in exc.errors()
    ]


def parse_json(schema: type[S], *, required: bool = True) -> S:
    body = request.get_json(silent=True)
    if body is None:
        if required:
            raise BadRequest("The request body must be JSON (Content-Type: application/json).")
        body = {}
    if not isinstance(body, dict):
        raise BadRequest("The request body must be a JSON object.")
    try:
        return schema.model_validate(body)
    except ValidationError as exc:
        raise ValidationFailed("The request body is invalid.", details=_details(exc)) from exc


def parse_query(schema: type[S]) -> S:
    try:
        return schema.model_validate(request.args.to_dict())
    except ValidationError as exc:
        raise ValidationFailed("The query parameters are invalid.", details=_details(exc)) from exc


def paginated(items: list[dict], total: int, page: Pagination) -> dict:
    return {"items": items, "total": total, "limit": page.limit, "offset": page.offset}
