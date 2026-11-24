from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from deeco.modules.platform.schemas import StaffUser

# Fixed identity for local development only. Real sign-in (Google, Entra) replaces the body of
# current_staff_user in #19; routes keep depending on it and do not change.
DEV_STAFF_USER = StaffUser(id="dev-staff", email="dev@example.com", full_name="Local Developer")


def current_staff_user(request: Request) -> StaffUser:
    if request.app.state.settings.app_env != "local":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required"
        )
    return DEV_STAFF_USER


StaffUserDep = Annotated[StaffUser, Depends(current_staff_user)]
