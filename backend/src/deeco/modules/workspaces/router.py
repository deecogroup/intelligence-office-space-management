from typing import Annotated

from fastapi import APIRouter, Path, Query, status

from deeco.core.database import SessionDep
from deeco.modules.workspaces import service
from deeco.modules.workspaces.schemas import WorkspaceCreate, WorkspaceRead

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


@router.post("", status_code=status.HTTP_201_CREATED)
def create_workspace(data: WorkspaceCreate, session: SessionDep) -> WorkspaceRead:
    return service.create_workspace(session, data)


@router.get("")
def list_workspaces(
    session: SessionDep,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[WorkspaceRead]:
    return service.list_workspaces(session, offset=offset, limit=limit)


@router.get("/{workspace_id}")
def get_workspace(workspace_id: Annotated[int, Path(gt=0)], session: SessionDep) -> WorkspaceRead:
    return service.get_workspace(session, workspace_id)
