from __future__ import annotations

from sqlalchemy import func, select

from ..extensions import db
from ..models import User
from ..utils.errors import Conflict, NotFound
from ..utils.validation import Pagination, UserCreate


def create_user(data: UserCreate) -> User:
    email = data.email.lower()
    if db.session.scalar(select(User.id).where(User.email == email)) is not None:
        raise Conflict(f"A user with email {email} already exists.")
    user = User(name=data.name, email=email)
    db.session.add(user)
    db.session.commit()   # the unique index still guards a race between two requests
    return user


def list_users(page: Pagination) -> tuple[list[User], int]:
    total = db.session.scalar(select(func.count(User.id)))
    users = db.session.scalars(
        select(User).order_by(User.id).limit(page.limit).offset(page.offset)
    ).all()
    return list(users), total


def get_user(user_id: int) -> User:
    user = db.session.get(User, user_id)
    if user is None:
        raise NotFound(f"User {user_id} not found.")
    return user
