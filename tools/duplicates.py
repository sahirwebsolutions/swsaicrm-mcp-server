"""Duplicate-contact pre-check — FastAPI /api/v1/contacts/duplicates/check.

Call this BEFORE create_contact so the AI can avoid creating a duplicate. Matches by
email, then phone, then name (most→least reliable). Read-only.
"""

from __future__ import annotations

from typing import Any, ClassVar

from pydantic import BaseModel, Field, model_validator

from middleware import ToolContext
from tools.base import BaseTool, ToolExecuteContext, validate_args


class CheckDuplicatesParams(BaseModel):
    model_config = {"extra": "forbid"}

    email: str | None = Field(None, max_length=320)
    phone: str | None = Field(None, max_length=64)
    name: str | None = Field(None, max_length=255)

    @model_validator(mode="after")
    def _at_least_one(self) -> "CheckDuplicatesParams":
        if not any([self.email, self.phone, self.name]):
            raise ValueError("Provide at least one of email, phone, or name.")
        return self


class CheckDuplicatesTool(BaseTool):
    name: ClassVar[str] = "check_duplicates"
    description: ClassVar[str] = (
        "Use BEFORE creating a contact to check whether one already exists with the same "
        "email, phone, or name. Returns any likely matches so you can update instead of "
        "duplicating. Read-only."
    )

    @classmethod
    def input_schema(cls) -> dict[str, Any]:
        return CheckDuplicatesParams.model_json_schema()

    async def run(self, ctx: ToolContext, params: dict[str, Any]) -> dict[str, Any]:
        p = validate_args(params, CheckDuplicatesParams)
        ws = ctx.auth.workspace_id
        query: dict[str, Any] = {"workspace_id": ws}
        if p.email:
            query["email"] = str(p.email).strip()
        if p.phone:
            query["phone"] = str(p.phone).strip()
        if p.name:
            query["name"] = str(p.name).strip()
        resp = await ctx.client._request_with_retries(
            "GET",
            "/api/v1/contacts/duplicates/check",
            auth=ctx.auth,
            params=query,
        )
        body = ctx.client.raise_for_status(resp)
        if not isinstance(body, dict):
            body = {}
        matches = body.get("matches") if isinstance(body.get("matches"), list) else []
        slim = [
            {
                "id": m.get("id"),
                "name": m.get("name"),
                "email": m.get("email"),
                "phone": m.get("phone") or m.get("phone_number"),
                "status": m.get("status"),
            }
            for m in matches
            if isinstance(m, dict)
        ]
        te = ToolExecuteContext(
            user_id=ctx.auth.user_id,
            workspace_id=ctx.auth.workspace_id,
            request_id=ctx.request_id,
        )
        return self.wrap_result(
            {
                "is_duplicate": bool(body.get("is_duplicate") or slim),
                "matched_by": body.get("matched_by"),
                "count": int(body.get("count") or len(slim)),
                "matches": slim,
            },
            te,
        )
