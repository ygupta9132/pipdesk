"""Request schemas (pydantic) and helpers that turn bad input into a 400 or 422."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal, TypeVar

from flask import request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictBool, ValidationError, model_validator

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


class CopyLinkCreate(Schema):
    master_account_id: int = Field(gt=0)
    slave_account_id: int = Field(gt=0)
    volume_multiplier: Decimal = Field(default=Decimal("1.00"), gt=0, le=100, decimal_places=2)

    @model_validator(mode="after")
    def _two_different_accounts(self):
        if self.master_account_id == self.slave_account_id:
            raise ValueError("master_account_id and slave_account_id must be different accounts")
        return self


class CopyLinkUpdate(Schema):
    is_active: StrictBool | None = None
    volume_multiplier: Decimal | None = Field(default=None, gt=0, le=100, decimal_places=2)

    @model_validator(mode="after")
    def _something_to_change(self):
        if self.is_active is None and self.volume_multiplier is None:
            raise ValueError("send is_active and/or volume_multiplier")
        return self


class CopyLinkQuery(Pagination):
    master_account_id: int | None = Field(default=None, gt=0)
    slave_account_id: int | None = Field(default=None, gt=0)


class CopiedPositionQuery(Pagination):
    status: Literal["pending", "open", "closed", "skipped", "failed"] | None = None


class SimulatedOrder(Schema):
    symbol: str = Field(min_length=1, max_length=32)
    side: Literal["buy", "sell"]
    volume: Decimal = Field(gt=0, le=100, decimal_places=2)


class SimulatedClose(Schema):
    volume: Decimal | None = Field(default=None, gt=0, le=100, decimal_places=2)   # omit: close all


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
