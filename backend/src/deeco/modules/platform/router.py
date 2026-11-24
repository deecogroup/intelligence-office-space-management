from fastapi import APIRouter

from deeco.modules.platform.auth import StaffUserDep
from deeco.modules.platform.schemas import StaffUser

router = APIRouter(prefix="/platform", tags=["platform"])


@router.get("/me")
def me(user: StaffUserDep) -> StaffUser:
    return user
