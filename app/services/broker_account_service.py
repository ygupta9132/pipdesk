from __future__ import annotations

from sqlalchemy import select

from ..extensions import db
from ..models import BrokerAccount
from ..utils.crypto import decrypt_secret, encrypt_secret
from ..utils.errors import Conflict, NotFound
from ..utils.validation import BrokerAccountCreate
from .mt5.base import Credentials
from .user_service import get_user


def add_broker_account(user_id: int, data: BrokerAccountCreate) -> BrokerAccount:
    get_user(user_id)  # 404 if the user does not exist
    exists = db.session.scalar(
        select(BrokerAccount.id).where(
            BrokerAccount.login == data.login, BrokerAccount.server == data.server
        )
    )
    if exists is not None:
        raise Conflict(f"Account {data.login} on {data.server} is already registered.")
    account = BrokerAccount(
        user_id=user_id,
        login=data.login,
        server=data.server,
        password_encrypted=encrypt_secret(data.password),
    )
    db.session.add(account)
    db.session.commit()
    return account


def list_broker_accounts(user_id: int) -> list[BrokerAccount]:
    get_user(user_id)
    return list(db.session.scalars(
        select(BrokerAccount).where(BrokerAccount.user_id == user_id).order_by(BrokerAccount.id)
    ).all())


def get_broker_account(account_id: int) -> BrokerAccount:
    account = db.session.get(BrokerAccount, account_id)
    if account is None:
        raise NotFound(f"Broker account {account_id} not found.")
    return account


def credentials_for(account: BrokerAccount) -> Credentials:
    return Credentials(
        login=account.login,
        password=decrypt_secret(account.password_encrypted),
        server=account.server,
    )
