from pydantic import BaseModel


class StaffUser(BaseModel):
    id: str
    email: str
    full_name: str
    role: str = "staff"
