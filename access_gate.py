"""Ask the CRM which tools this connection may call. An empty set means no."""

from __future__ import annotations

import hashlib
from typing import Any

from auth import AuthContext
from client import CRMClient, UpstreamError

ALLOW_TTL_S = 45.0
DENY_TTL_S = 15.0


async def _session(client: CRMClient, cache: Any, auth: AuthContext) -> dict[str, Any]:
    key = "api-allow:" + hashlib.sha256(auth.token.encode("utf-8")).hexdigest()
    cached = cache.get(key)
    if isinstance(cached, dict):
        return cached

    try:
        response = await client._request_with_retries(
            "GET",
            "/api/v1/api-access/session",
            auth=auth,
            params={"workspace_id": auth.workspace_id},
        )
        body = client.raise_for_status(response)
    except UpstreamError as exc:
        denied = {"tools": [], "callable": [], "error": exc.message or "This connection cannot use the API"}
        cache.set(key, denied, ttl_s=DENY_TTL_S)
        return denied

    names = [str(name) for name in (body.get("tools") or []) if name]
    callable_names = [str(name) for name in (body.get("callable_tools") or names) if name]
    entry = {"tools": names, "callable": callable_names, "error": None}
    cache.set(key, entry, ttl_s=ALLOW_TTL_S)
    return entry


async def allowed_tools(
    client: CRMClient,
    cache: Any,
    auth: AuthContext,
    *,
    for_call: bool = False,
) -> tuple[set[str], str | None]:
    """Tools to list, or with ``for_call`` the tools that may run (listed plus retiring ones)."""
    entry = await _session(client, cache, auth)
    names = entry.get("callable") if for_call else entry.get("tools")
    return set(names or []), entry.get("error")
