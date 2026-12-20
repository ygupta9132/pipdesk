"""Copy links: which master account's trades are copied onto which slave account."""

from __future__ import annotations

from sqlalchemy import func, select

from ..extensions import db
from ..models import CopiedPosition, CopyLink
from ..utils.errors import Conflict, NotFound
from ..utils.validation import CopiedPositionQuery, CopyLinkCreate, CopyLinkQuery, CopyLinkUpdate
from .broker_account_service import get_broker_account


def _is_slave(account_id: int) -> bool:
    return db.session.scalar(
        select(CopyLink.id).where(CopyLink.slave_account_id == account_id).limit(1)
    ) is not None


def _is_master(account_id: int) -> bool:
    return db.session.scalar(
        select(CopyLink.id).where(CopyLink.master_account_id == account_id).limit(1)
    ) is not None


def create_link(data: CopyLinkCreate) -> CopyLink:
    master = get_broker_account(data.master_account_id)   # 404 if unknown
    slave = get_broker_account(data.slave_account_id)
    exists = db.session.scalar(
        select(CopyLink.id).where(CopyLink.master_account_id == master.id,
                                  CopyLink.slave_account_id == slave.id)
    )
    if exists is not None:
        raise Conflict(f"Account {slave.id} already copies account {master.id} (copy link {exists}).")
    # An account is a master or a slave, never both, so copies are never copied
    # again: no chains (A to B to C) and no loops (A to B to A). The copier also
    # ignores master positions carrying its own magic number, as a second guard.
    if _is_slave(master.id):
        raise Conflict(f"Account {master.id} copies another account, so it cannot be a master.")
    if _is_master(slave.id):
        raise Conflict(f"Account {slave.id} is a master, so it cannot copy another account.")
    link = CopyLink(master_account_id=master.id, slave_account_id=slave.id,
                    volume_multiplier=data.volume_multiplier)
    db.session.add(link)
    db.session.commit()
    return link


def get_link(link_id: int) -> CopyLink:
    link = db.session.get(CopyLink, link_id)
    if link is None:
        raise NotFound(f"Copy link {link_id} not found.")
    return link


def update_link(link_id: int, data: CopyLinkUpdate) -> CopyLink:
    link = get_link(link_id)
    if data.is_active is not None:
        link.is_active = data.is_active
    if data.volume_multiplier is not None:
        link.volume_multiplier = data.volume_multiplier    # applies to new copies only
    db.session.commit()
    return link


def list_links(query: CopyLinkQuery) -> tuple[list[CopyLink], int]:
    stmt = select(CopyLink)
    if query.master_account_id is not None:
        stmt = stmt.where(CopyLink.master_account_id == query.master_account_id)
    if query.slave_account_id is not None:
        stmt = stmt.where(CopyLink.slave_account_id == query.slave_account_id)
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.session.scalars(stmt.order_by(CopyLink.id).limit(query.limit).offset(query.offset)).all()
    return list(rows), total


def list_copied_positions(link_id: int, query: CopiedPositionQuery) -> tuple[list[CopiedPosition], int]:
    get_link(link_id)
    stmt = select(CopiedPosition).where(CopiedPosition.copy_link_id == link_id)
    if query.status is not None:
        stmt = stmt.where(CopiedPosition.status == query.status)
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.session.scalars(
        stmt.order_by(CopiedPosition.id.desc()).limit(query.limit).offset(query.offset)
    ).all()
    return list(rows), total
