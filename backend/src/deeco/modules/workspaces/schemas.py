from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

WorkspaceName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]


class WorkspaceCreate(BaseModel):
    name: WorkspaceName


class WorkspaceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
