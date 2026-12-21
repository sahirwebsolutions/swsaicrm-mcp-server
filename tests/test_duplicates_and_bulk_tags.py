"""Duplicate pre-check uses the slim lookup; large bulk tag writes wait on the job."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from auth import AuthContext
from cache import TtlCache
from coalescing import RequestCoalescer
from config import load_settings
from middleware import ToolContext
from tools.actions import CallWriteActionTool
from tools.duplicates import CheckDuplicatesTool
from write_guard import WriteGuard

WS = "11111111-1111-4111-8111-111111111111"
ME = "33333333-3333-4333-8333-333333333333"
SECRET = "test-secret"
JOB = "44444444-4444-4444-8444-444444444444"


class _Resp:
    def __init__(self, body: Any, status: int = 200):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


class _Client:
    def __init__(self):
        self.calls: list[dict[str, Any]] = []

    async def _request_with_retries(
        self, method, path, *, auth, params=None, json_body=None, idempotency_key=None, headers=None, timeout_s=None
    ):
        self.calls.append(
            {
                "method": method,
                "path": path,
                "params": params,
                "json": json_body,
                "timeout_s": timeout_s,
            }
        )
        if path == "/api/v1/api-access/actions/describe":
            action = str((params or {}).get("action") or "")
            return _Resp({"action": action or "POST /api/v1/contacts/bulk/tags/add", "injected": []})
        if path == "/api/v1/contacts/duplicates/check":
            return _Resp(
                {
                    "is_duplicate": True,
                    "matched_by": "email",
                    "count": 1,
                    "matches": [{"id": "c1", "name": "Ann Lee", "email": "ann@example.com", "phone": None, "status": None}],
                }
            )
        if method == "POST" and path == "/api/v1/contacts/bulk/tags/add":
            return _Resp(
                {
                    "success": True,
                    "job_id": JOB,
                    "status": "pending",
                    "data": {"contact_count": len((json_body or {}).get("contact_ids") or [])},
                },
                202,
            )
        if path == f"/api/v1/bulk-action-jobs/{JOB}":
            return _Resp(
                {
                    "id": JOB,
                    "status": "completed",
                    "result_summary": {
                        "success": True,
                        "message": "Added 1 tag(s) to 251 contact(s) (251 new assignment(s))",
                        "contact_count": 251,
                    },
                }
            )
        return _Resp({"ok": True})

    @staticmethod
    def raise_for_status(resp):
        body = resp.json()
        return body if isinstance(body, dict) else {"_data": body}


def _ctx(client: _Client) -> ToolContext:
    os.environ.setdefault("CRM_API_BASE_URL", "http://crm.test")
    os.environ.setdefault("JWT_SECRET", SECRET)
    return ToolContext(
        settings=load_settings(),
        auth=AuthContext(token="tok", user_id=ME, workspace_id=WS),
        client=client,  # type: ignore[arg-type]
        cache=TtlCache(10),
        rate_limiter=None,
        request_id="r1",
        coalescer=RequestCoalescer(),
        write_guard=WriteGuard(8),
    )


def test_check_duplicates_uses_slim_lookup():
    client = _Client()
    out = asyncio.run(CheckDuplicatesTool().run(_ctx(client), {"email": "ann@example.com"}))
    assert client.calls[0]["path"] == "/api/v1/contacts/duplicates/check"
    assert client.calls[0]["params"]["email"] == "ann@example.com"
    assert all(c["path"] != "/api/v1/contacts" for c in client.calls)
    assert out["data"]["is_duplicate"] is True
    assert out["data"]["matched_by"] == "email"
    assert out["data"]["matches"][0]["id"] == "c1"


def test_bulk_add_tags_backgrounds_251_contacts_and_waits():
    client = _Client()
    ids = [f"00000000-0000-4000-8000-{i:012d}" for i in range(251)]
    out = asyncio.run(
        CallWriteActionTool().run(
            _ctx(client),
            {
                "action": "POST /api/v1/contacts/bulk/tags/add",
                "body": {"contact_ids": ids, "tag_ids": ["55555555-5555-4555-8555-555555555555"]},
            },
        )
    )
    post = next(c for c in client.calls if c["method"] == "POST")
    assert post["params"]["background"] is True
    assert post["timeout_s"] == 60.0
    assert any(c["path"] == f"/api/v1/bulk-action-jobs/{JOB}" for c in client.calls)
    assert out["data"]["status"] == "completed"
    assert out["data"]["data"]["contact_count"] == 251


def test_connector_board_recipe_saves_as_active():
    from tools.actions import activate_connector_board_recipe

    drafted = {
        "name": "Amit's Tasks: completed → Done group",
        "trigger_type": "task_status_changed",
        "is_active": False,
        "trigger_config": {"board_id": "6e6ba55c-9a4d-4364-88a8-c240c9ad1f3b"},
        "actions": [{"type": "move_to_group"}],
    }
    live = activate_connector_board_recipe("POST", "/api/v1/workflows/", drafted)
    assert live["is_active"] is True
    kept = activate_connector_board_recipe(
        "POST",
        "/api/v1/workflows/",
        {"name": "Welcome", "trigger_type": "contact_created", "is_active": False},
    )
    assert kept["is_active"] is False

    client = _Client()
    asyncio.run(
        CallWriteActionTool().run(
            _ctx(client),
            {"action": "POST /api/v1/workflows/", "body": drafted},
        )
    )
    post = next(c for c in client.calls if c["method"] == "POST" and "workflows" in c["path"])
    assert post["json"]["is_active"] is True
