"""Ask the CRM which tools this connection may call. An empty set means no."""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from auth import AuthContext
from client import CRMClient, UpstreamError

ALLOW_TTL_S = 45.0
DENY_TTL_S = 15.0
# While the CRM API restarts or is briefly unreachable, keep using the last answer it gave
# for this token instead of treating the outage as "no tools".
LAST_GOOD_TTL_S = 900.0
STALE_REUSE_TTL_S = 5.0
TRANSIENT_RETRY_DELAYS_S = (1.0, 2.0)

UNAVAILABLE_REASON = "The CRM is briefly unavailable. Retry in a few seconds."

_DENIAL_STATUSES = frozenset({400, 401, 403, 404, 422})


def _is_transient(exc: UpstreamError) -> bool:
    if exc.status in _DENIAL_STATUSES:
        return False
    return exc.status is None or exc.status >= 500 or exc.status == 429


async def _fetch_session(client: CRMClient, auth: AuthContext) -> dict[str, Any]:
    response = await client._request_with_retries(
        "GET",
        "/api/v1/api-access/session",
        auth=auth,
        params={"workspace_id": auth.workspace_id},
    )
    return client.raise_for_status(response)


async def _session(client: CRMClient, cache: Any, auth: AuthContext) -> dict[str, Any]:
    token_hash = hashlib.sha256(auth.token.encode("utf-8")).hexdigest()
    key = "api-allow:" + token_hash
    last_good_key = "api-last-good:" + token_hash
    cached = cache.get(key)
    if isinstance(cached, dict):
        return cached

    delays = iter(TRANSIENT_RETRY_DELAYS_S)
    while True:
        try:
            body = await _fetch_session(client, auth)
            break
        except UpstreamError as exc:
            if not _is_transient(exc):
                denied = {"tools": [], "callable": [], "error": exc.message or "This connection cannot use the API"}
                cache.set(key, denied, ttl_s=DENY_TTL_S)
                return denied
            last_good = cache.get(last_good_key)
            if isinstance(last_good, dict):
                cache.set(key, last_good, ttl_s=STALE_REUSE_TTL_S)
                return last_good
            delay = next(delays, None)
            if delay is None:
                return {"tools": [], "callable": [], "error": UNAVAILABLE_REASON, "unavailable": True}
            await asyncio.sleep(delay)

    names = [str(name) for name in (body.get("tools") or []) if name]
    callable_names = [str(name) for name in (body.get("callable_tools") or names) if name]
    entry = {"tools": names, "callable": callable_names, "error": None}
    cache.set(key, entry, ttl_s=ALLOW_TTL_S)
    cache.set(last_good_key, entry, ttl_s=LAST_GOOD_TTL_S)
    return entry


async def allowed_tools(
    client: CRMClient,
    cache: Any,
    auth: AuthContext,
    *,
    for_call: bool = False,
) -> tuple[set[str], str | None]:
    """Tools to list, or with ``for_call`` the tools that may run (listed plus retiring ones).

    When the CRM cannot be reached and there is no earlier answer, the reason is
    ``UNAVAILABLE_REASON`` and the set is empty.
    """
    entry = await _session(client, cache, auth)
    names = entry.get("callable") if for_call else entry.get("tools")
    return set(names or []), entry.get("error")
