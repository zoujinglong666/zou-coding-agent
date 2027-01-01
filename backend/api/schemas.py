from __future__ import annotations

from pydantic import BaseModel, Field


class CreateSessionBody(BaseModel):
    workspace_path: str = Field(min_length=1)
    title: str = ""


class CreateTaskBody(BaseModel):
    goal: str = Field(min_length=1)


class ResolveApprovalBody(BaseModel):
    approved: bool
