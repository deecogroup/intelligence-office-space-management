import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from deeco.core.database import SessionDep
from deeco.core.tenancy import TenantIdDep
from deeco.modules.channels import service
from deeco.modules.channels.schemas import RequestListItem, RequestRead
from deeco.modules.channels.statuses import STATUSES

router = APIRouter(prefix="/requests", tags=["requests"])

StatusGroup = Literal["needs_staff", "waiting_on_customer", "closed"]
Status = Literal[STATUSES]  # type: ignore[valid-type]


@router.get("")
def list_requests(
    tenant_id: TenantIdDep,
    session: SessionDep,
    group: StatusGroup | None = None,
    status: Status | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[RequestListItem]:
    return service.list_requests(
        session, tenant_id, group=group, status=status, offset=offset, limit=limit
    )


@router.get("/{request_id}")
def get_request(request_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep) -> RequestRead:
    return service.get_request(session, tenant_id, request_id)
