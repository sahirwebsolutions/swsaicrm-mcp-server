"""Offer CRM catalog tools (Copilot actions) over MCP, run through the unified executor.

Definitions carry no tenant data, so one copy per process serves every caller. The copy is
revalidated with an ETag every two minutes by one request at a time; callers never wait on a
refresh once a copy exists. Native tools win when a name exists in both places.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, ClassVar

from auth import AuthContext
from client import CRMClient, UpstreamError
from tools.base import BaseTool
from unified_transport import execute_via_unified

if TYPE_CHECKING:
    from middleware import ToolContext

logger = logging.getLogger("crm_mcp.catalog")

CATALOG_PATH = "/api/v1/apps/catalog/tools"
REFRESH_EVERY_S = 120.0
RETRY_AFTER_FAILURE_S = 15.0


class CatalogTool(BaseTool):
    """One catalog tool. Subclasses are built from the CRM definitions at runtime."""

    schema: ClassVar[dict[str, Any]] = {"type": "object", "properties": {}}

    @classmethod
    def input_schema(cls) -> dict[str, Any]:
        return cls.schema

    async def run(self, ctx: "ToolContext", params: dict[str, Any]) -> dict[str, Any]:
        payload = dict(params)
        confirmation = payload.pop("confirmation_token", None)
        return await execute_via_unified(
            ctx.client,
            ctx.auth,
            tool_name=self.name,
            payload=payload,
            confirmation_token=str(confirmation) if confirmation else None,
        )


def _schema(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict) and raw.get("type") == "object":
        return raw
    return {"type": "object", "properties": {}}


def _tool_class(item: dict[str, Any]) -> type[BaseTool] | None:
    name = str(item.get("name") or "").strip()
    if not name or not name.replace("_", "").isalnum():
        return None
    risk = str(item.get("risk") or "write")
    description = str(item.get("description") or item.get("label") or name).strip()
    return type(
        f"CatalogTool_{name}",
        (CatalogTool,),
        {
            "name": name,
            "description": description,
            "read_only": risk == "read",
            "destructive": risk == "destructive",
            "schema": _schema(item.get("input_schema")),
        },
    )


class CatalogBridge:
    def __init__(self, native: dict[str, type[BaseTool]]) -> None:
        self._native = native
        self._tools: dict[str, type[BaseTool]] = {}
        self._etag = ""
        self._next_check = 0.0
        self._lock = asyncio.Lock()

    async def _refresh(self, client: CRMClient, auth: AuthContext) -> None:
        headers = {"If-None-Match": self._etag} if self._etag else None
        try:
            response = await client._request_with_retries(  # noqa: SLF001 — shared client transport
                "GET",
                CATALOG_PATH,
                auth=auth,
                params={"workspace_id": auth.workspace_id},
                headers=headers,
            )
        except UpstreamError as exc:
            logger.warning("catalog_refresh_failed status=%s error=%s", exc.status, exc.code)
            self._next_check = time.monotonic() + RETRY_AFTER_FAILURE_S
            return
        if response.status_code == 304:
            self._next_check = time.monotonic() + REFRESH_EVERY_S
            return
        try:
            body = CRMClient.raise_for_status(response)
        except UpstreamError as exc:
            logger.warning("catalog_refresh_failed status=%s error=%s", exc.status, exc.code)
            self._next_check = time.monotonic() + RETRY_AFTER_FAILURE_S
            return
        tools: dict[str, type[BaseTool]] = {}
        for item in body.get("tools") or []:
            if not isinstance(item, dict) or str(item.get("name") or "") in self._native:
                continue
            cls = _tool_class(item)
            if cls is not None:
                tools[cls.name] = cls
        self._tools = tools
        self._etag = response.headers.get("etag", "")
        self._next_check = time.monotonic() + REFRESH_EVERY_S

    async def tools(self, client: CRMClient, auth: AuthContext) -> dict[str, type[BaseTool]]:
        if time.monotonic() < self._next_check:
            return self._tools
        if self._tools and self._lock.locked():
            return self._tools
        async with self._lock:
            if time.monotonic() >= self._next_check:
                await self._refresh(client, auth)
        return self._tools

    async def get(self, client: CRMClient, auth: AuthContext, name: str) -> type[BaseTool] | None:
        return (await self.tools(client, auth)).get(name)
