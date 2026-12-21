"""Catalog-tool bridge, session gate, and app attribution headers."""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

import catalog_bridge
from access_gate import allowed_tools
from auth import AuthContext, auth_headers
from cache import TtlCache
from catalog_bridge import CatalogBridge
from client import CRMClient
from context_state import app_client_var
from tools.base import BaseTool

AUTH = AuthContext(token="t", user_id="u", workspace_id="w")

DEFINITIONS = {
    "version": "v1",
    "tools": [
        {"name": "list_pipelines_report", "risk": "read", "description": "Pipeline report", "input_schema": {"type": "object", "properties": {"days": {"type": "integer"}}}},
        {"name": "delete_segment", "risk": "destructive", "description": "Delete a segment"},
        {"name": "search_contacts", "risk": "read", "description": "Catalog copy"},
        {"name": "bad name!", "risk": "read"},
    ],
}


class NativeSearch(BaseTool):
    name = "search_contacts"
    description = "native"

    @classmethod
    def input_schema(cls):
        return {"type": "object", "properties": {}}

    async def run(self, ctx, params):
        return {}


def _client():
    return CRMClient("http://localhost:9999", timeout_s=5.0, max_retries=0)


@pytest.mark.asyncio
async def test_bridge_builds_tools_and_native_wins():
    client = _client()
    bridge = CatalogBridge({"search_contacts": NativeSearch})
    try:
        response = httpx.Response(200, json=DEFINITIONS, headers={"etag": '"v1"'})
        with patch.object(client._client, "request", new=AsyncMock(return_value=response)):
            tools = await bridge.tools(client, AUTH)
    finally:
        await client.aclose()
    assert set(tools) == {"list_pipelines_report", "delete_segment"}
    report = tools["list_pipelines_report"]
    assert report.is_read_only()
    assert report.input_schema()["properties"]["days"]["type"] == "integer"
    assert tools["delete_segment"].is_destructive()
    assert tools["delete_segment"].input_schema() == {"type": "object", "properties": {}}


@pytest.mark.asyncio
async def test_bridge_revalidates_with_etag_and_keeps_copy(monkeypatch):
    client = _client()
    bridge = CatalogBridge({})
    first = httpx.Response(200, json=DEFINITIONS, headers={"etag": '"v1"'})
    not_modified = httpx.Response(304)
    mock = AsyncMock(side_effect=[first, not_modified, httpx.Response(503)])
    try:
        with patch.object(client._client, "request", new=mock):
            await bridge.tools(client, AUTH)
            monkeypatch.setattr(bridge, "_next_check", 0.0)
            again = await bridge.tools(client, AUTH)
            assert mock.call_args.kwargs["headers"]["If-None-Match"] == '"v1"'
            monkeypatch.setattr(bridge, "_next_check", 0.0)
            after_failure = await bridge.tools(client, AUTH)
    finally:
        await client.aclose()
    assert "list_pipelines_report" in again
    assert "list_pipelines_report" in after_failure


@pytest.mark.asyncio
async def test_catalog_tool_runs_through_unified_execute(monkeypatch):
    seen = {}

    async def fake_execute(client, auth, *, tool_name, payload, confirmation_token=None):
        seen.update(tool=tool_name, payload=payload, confirmation=confirmation_token)
        return {"data": {"ok": True}}

    monkeypatch.setattr(catalog_bridge, "execute_via_unified", fake_execute)
    cls = catalog_bridge._tool_class({"name": "delete_segment", "risk": "destructive"})
    ctx = type("Ctx", (), {"client": None, "auth": AUTH})()
    out = await cls().run(ctx, {"segment_id": "s1", "confirmation_token": "ok"})
    assert out == {"data": {"ok": True}}
    assert seen == {"tool": "delete_segment", "payload": {"segment_id": "s1"}, "confirmation": "ok"}


@pytest.mark.asyncio
async def test_gate_lists_visible_and_calls_retiring_tools():
    client = _client()
    cache = TtlCache(30)
    body = {"tools": ["search_contacts"], "callable_tools": ["search_contacts", "create_segment"]}
    try:
        with patch.object(client._client, "request", new=AsyncMock(return_value=httpx.Response(200, json=body))) as mock:
            listed, _ = await allowed_tools(client, cache, AUTH)
            callable_, _ = await allowed_tools(client, cache, AUTH, for_call=True)
            assert mock.await_count == 1
    finally:
        await client.aclose()
    assert listed == {"search_contacts"}
    assert callable_ == {"search_contacts", "create_segment"}


def test_headers_carry_client_and_tool_call():
    token = app_client_var.set("claude-ai")
    try:
        headers = auth_headers(AUTH, "rid-1")
    finally:
        app_client_var.reset(token)
    assert headers["X-App-Client"] == "claude-ai"
    assert headers["X-Tool-Call-Id"] == "rid-1"
    assert "X-App-Client" not in auth_headers(AUTH, "rid-2")
