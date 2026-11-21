from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core.exceptions import ConflictError, NotFoundError
from deeco.modules.users.models import User
from deeco.modules.users.schemas import UserCreate, UserRead


def create_user(session: Session, data: UserCreate) -> UserRead:
    user = User(email=data.email, full_name=data.full_name)
    session.add(user)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if session.scalar(select(User.id).where(User.email == data.email)) is not None:
            raise ConflictError("A user with this email already exists") from exc
        raise
    session.refresh(user)
    return UserRead.model_validate(user)


def get_user(session: Session, user_id: int) -> UserRead:
    user = session.get(User, user_id)
    if user is None:
        raise NotFoundError("User not found")
    return UserRead.model_validate(user)


def list_users(session: Session, *, offset: int, limit: int) -> list[UserRead]:
    rows = session.scalars(select(User).order_by(User.id).offset(offset).limit(limit))
    return [UserRead.model_validate(row) for row in rows]
