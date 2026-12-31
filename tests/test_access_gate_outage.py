import asyncio

import httpx

import access_gate
from access_gate import UNAVAILABLE_REASON, allowed_tools
from auth import AuthContext
from cache import TtlCache
from client import CRMClient
from errors import safe_upstream_detail

AUTH = AuthContext(user_id="u1", workspace_id="w1", token="tok-1")


class _ScriptedClient(CRMClient):
    """Answers /api-access/session from a list of (status, body) responses."""

    def __init__(self, responses):
        super().__init__("https://crm.test", max_retries=0)
        self._responses = list(responses)
        self.calls = 0

    async def _request_with_retries(self, method, path, **kwargs):
        self.calls += 1
        status, body = self._responses.pop(0) if self._responses else (502, None)
        request = httpx.Request(method, f"https://crm.test{path}")
        if body is None:
            return httpx.Response(status, text="<html>502 Bad Gateway</html>", request=request)
        return httpx.Response(status, json=body, request=request)


def _run(coro):
    return asyncio.run(coro)


def _no_sleep(monkeypatch):
    async def fast_sleep(_s):
        return None

    monkeypatch.setattr(access_gate.asyncio, "sleep", fast_sleep)


def test_outage_reuses_last_known_tools(monkeypatch):
    _no_sleep(monkeypatch)
    cache = TtlCache(10)
    client = _ScriptedClient([(200, {"tools": ["list_tasks", "get_task"]}), (502, None)])
    names, reason = _run(allowed_tools(client, cache, AUTH, for_call=True))
    assert names == {"list_tasks", "get_task"} and reason is None

    cache.invalidate_prefix("api-allow:")
    names, reason = _run(allowed_tools(client, cache, AUTH, for_call=True))
    assert names == {"list_tasks", "get_task"}
    assert reason is None


def test_outage_without_history_is_unavailable_not_denied(monkeypatch):
    _no_sleep(monkeypatch)
    client = _ScriptedClient([(502, None), (502, None), (502, None)])
    names, reason = _run(allowed_tools(client, TtlCache(10), AUTH, for_call=True))
    assert names == set()
    assert reason == UNAVAILABLE_REASON
    assert client.calls == 3


def test_outage_recovers_within_retries(monkeypatch):
    _no_sleep(monkeypatch)
    client = _ScriptedClient([(502, None), (200, {"tools": ["get_me"]})])
    names, reason = _run(allowed_tools(client, TtlCache(10), AUTH))
    assert names == {"get_me"} and reason is None


def test_real_denial_is_still_denied(monkeypatch):
    _no_sleep(monkeypatch)
    client = _ScriptedClient([(403, {"detail": "API access is turned off for this workspace"})])
    names, reason = _run(allowed_tools(client, TtlCache(10), AUTH, for_call=True))
    assert names == set()
    assert reason == "API access is turned off for this workspace"
    assert client.calls == 1


def test_structured_detail_message_is_shown():
    body = {"detail": {"code": "network_not_approved", "message": "This network isn't approved."}}
    assert safe_upstream_detail(body) == "This network isn't approved."
