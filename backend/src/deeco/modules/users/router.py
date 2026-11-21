from typing import Annotated

from fastapi import APIRouter, Path, Query, status

from deeco.core.database import SessionDep
from deeco.modules.users import service
from deeco.modules.users.schemas import UserCreate, UserRead

router = APIRouter(prefix="/users", tags=["users"])


@router.post("", status_code=status.HTTP_201_CREATED)
def create_user(data: UserCreate, session: SessionDep) -> UserRead:
    return service.create_user(session, data)


@router.get("")
def list_users(
    session: SessionDep,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[UserRead]:
    return service.list_users(session, offset=offset, limit=limit)


@router.get("/{user_id}")
def get_user(user_id: Annotated[int, Path(gt=0)], session: SessionDep) -> UserRead:
    return service.get_user(session, user_id)
