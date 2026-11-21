from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core.exceptions import ConflictError, NotFoundError
from deeco.modules.workspaces.models import Workspace
from deeco.modules.workspaces.schemas import WorkspaceCreate, WorkspaceRead


def create_workspace(session: Session, data: WorkspaceCreate) -> WorkspaceRead:
    workspace = Workspace(name=data.name)
    session.add(workspace)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if session.scalar(select(Workspace.id).where(Workspace.name == data.name)) is not None:
            raise ConflictError("A workspace with this name already exists") from exc
        raise
    session.refresh(workspace)
    return WorkspaceRead.model_validate(workspace)


def get_workspace(session: Session, workspace_id: int) -> WorkspaceRead:
    workspace = session.get(Workspace, workspace_id)
    if workspace is None:
        raise NotFoundError("Workspace not found")
    return WorkspaceRead.model_validate(workspace)


def list_workspaces(session: Session, *, offset: int, limit: int) -> list[WorkspaceRead]:
    rows = session.scalars(select(Workspace).order_by(Workspace.id).offset(offset).limit(limit))
    return [WorkspaceRead.model_validate(row) for row in rows]
