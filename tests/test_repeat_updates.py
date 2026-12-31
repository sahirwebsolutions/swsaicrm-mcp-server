"""B18: a repeated or second edit must reach the record, not replay an old answer or be refused."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from client import UpstreamError
from context_state import cache_principal_var
from tools.actions import CallWriteActionTool
from tools.boards import UpdateBoardTool
from tools.contacts import UpdateContactTool
from tools.deals import UpdateDealStageTool, UpdateDealTool, UpdatePipelineTool
from tools.tasks import CreateTaskTool, UpdateTaskStatusTool, UpdateTaskTool

from test_actions_and_transport import _ctx

TASK = "22222222-2222-4222-8222-222222222222"


class ReplayingApi:
    """Stands in for the API: a seen key replays the saved answer, or is refused if the body differs."""

    def __init__(self) -> None:
        self.saved: dict[tuple[str, str], Any] = {}
        self.writes: list[Any] = []

    async def _request_with_retries(self, method, path, *, json_body=None, idempotency_key=None, **_kw):
        if path.endswith("/actions/describe"):
            return {"injected": []}
        key = (idempotency_key, f"{method} {path}")
        if key not in self.saved:
            self.writes.append(json_body)
            self.saved[key] = (json_body, {"success": True, "n": len(self.writes)})
        body, answer = self.saved[key]
        if body != json_body:
            raise UpstreamError("conflict", 409, "Idempotency key reuse with different request payload")
        return answer

    @staticmethod
    def raise_for_status(resp):
        return resp


@pytest.fixture(autouse=True)
def direct_route(monkeypatch):
    monkeypatch.setenv("MCP_UNIFIED_EXECUTOR", "0")
    token = cache_principal_var.set("u")
    yield
    cache_principal_var.reset(token)


def _run(tool, calls):
    api = ReplayingApi()
    ctx = _ctx(api)  # type: ignore[arg-type]
    for params in calls:
        asyncio.run(tool().run(ctx, params))
    return api.writes


STATUSES = ["completed", "pending", "completed"]


@pytest.mark.parametrize("tool", [UpdateTaskStatusTool, UpdateTaskTool])
def test_done_pending_done_reaches_the_task(tool):
    writes = _run(tool, [{"task_id": TASK, "status": s} for s in STATUSES])
    assert [w["status"] for w in writes] == STATUSES


@pytest.mark.parametrize(
    ("action", "path_params", "body"),
    [
        ("PUT /api/v1/tasks/{task_id}", {"task_id": TASK}, lambda s: {"status": s}),
        ("POST /api/v1/tasks/bulk/update", {}, lambda s: {"task_ids": [TASK], "updates": {"status": s}}),
        ("POST /api/v1/tasks/bulk/patch", {}, lambda s: {"items": [{"task_id": TASK, "updates": {"status": s}}]}),
    ],
)
def test_action_tool_repeats_updates(action, path_params, body):
    calls = [{"action": action, "path_params": path_params, "body": body(s)} for s in STATUSES]
    assert _run(CallWriteActionTool, calls) == [body(s) for s in STATUSES]


@pytest.mark.parametrize(
    ("tool", "id_field", "field"),
    [
        (UpdateContactTool, "contact_id", "company"),
        (UpdateDealTool, "deal_id", "name"),
        (UpdateDealStageTool, "deal_id", "stage"),
        (UpdatePipelineTool, "pipeline_id", "name"),
        (UpdateBoardTool, "board_id", "name"),
    ],
)
def test_edits_and_reverts_reach_the_record(tool, id_field, field):
    writes = _run(tool, [{id_field: TASK, field: v} for v in ("A", "B", "A")])
    assert writes == [{field: v} for v in ("A", "B", "A")]


def test_own_key_still_makes_a_retry_safe():
    call = {"task_id": TASK, "status": "completed", "idempotency_key": "retry-0001"}
    assert len(_run(UpdateTaskStatusTool, [call, call])) == 1


def test_creates_are_still_not_duplicated():
    assert len(_run(CreateTaskTool, [{"title": "Call Amit"}] * 2)) == 1
    call = {"action": "POST /api/v1/tasks/", "body": {"title": "Call Amit"}}
    assert len(_run(CallWriteActionTool, [call, call])) == 1
