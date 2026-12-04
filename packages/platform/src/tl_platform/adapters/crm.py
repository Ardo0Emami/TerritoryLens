"""CRM HTTP client, policy of doc 07 §6."""

import random
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from tl_platform.ports import (
    AmbiguousOutcome,
    AuthExpired,
    NoteReceipt,
    PermanentError,
    TransientError,
)

TRANSIENT = {408, 425, 429, 500, 502, 503, 504}
MAX_RETRIES = 4
MAX_BYTES = 2 * 1024 * 1024
# connect 3 s, read 10 s, 15 s for everything else.
# shortcut: no wall-clock cap per call (httpx timeouts are per phase); add one if CRM trickles
TIMEOUT = httpx.Timeout(15.0, connect=3.0, read=10.0)


class _Note(BaseModel):  # extra fields ignored, missing required ones invalid
    receipt_id: str
    external_ref: str
    updated_at: str


class _Page(BaseModel):
    events: list[dict[str, Any]]
    next_cursor: str | None
    cut: int
    has_more: bool


class CrmHttpClient:
    """get_token(tenant_id, refresh) -> bearer or None; refresh=True forces a new credential."""

    def __init__(
        self,
        base_url: str,
        get_token: Callable[[str, bool], str | None] = lambda t, r: None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=TIMEOUT, transport=transport)
        self._token, self._sleep, self._rand = get_token, sleep, rand

    def _delay(self, n: int, resp: httpx.Response | None) -> float:
        ra = (
            resp.headers.get("Retry-After")
            if resp is not None and resp.status_code in (429, 503)
            else None
        )
        if ra is not None:
            try:
                d = min(float(ra), 60.0)
                if d >= 0:
                    return d * (1 + 0.1 * self._rand())
            except ValueError:
                pass
        return min(30.0, 2.0**n) * (0.5 + 0.5 * self._rand())

    def _request(self, method: str, tenant_id: str, path: str, **kw: Any) -> httpx.Response:
        refreshed, n = False, 0
        while True:
            tok = self._token(tenant_id, refreshed)
            headers = {"Authorization": f"Bearer {tok}"} if tok else {}
            resp: httpx.Response | None = None
            try:
                resp = self._http.request(method, path, headers=headers, **kw)
                if resp.status_code == 401:
                    if refreshed:
                        raise AuthExpired
                    refreshed = True
                    continue  # one refresh per operation, not counted as a retry
                if resp.status_code not in TRANSIENT:
                    return resp
                last: Exception = TransientError(f"http {resp.status_code}")
            except httpx.ReadTimeout:
                last = AmbiguousOutcome("read timeout after send")
            except (httpx.ConnectTimeout, httpx.TransportError):
                last = TransientError("connection failure")
            if n == MAX_RETRIES:
                if isinstance(last, TransientError) and resp is not None:
                    last.retry_after = (
                        self._delay(n, resp) if resp.headers.get("Retry-After") else None
                    )
                raise last
            self._sleep(self._delay(n, resp))
            n += 1

    @staticmethod
    def _receipt(resp: httpx.Response) -> NoteReceipt:
        if len(resp.content) > MAX_BYTES or "application/json" not in resp.headers.get(
            "content-type", ""
        ):
            raise PermanentError(resp.status_code)
        try:
            n = _Note.model_validate_json(resp.content)
        except ValidationError as e:
            raise PermanentError(resp.status_code) from e
        return {
            "receipt_id": n.receipt_id,
            "external_ref": n.external_ref,
            "remote_updated_at": n.updated_at,
        }

    def upsert_note(
        self, tenant_id: str, external_ref: str, body: Mapping[str, Any]
    ) -> NoteReceipt:
        r = self._request("PUT", tenant_id, f"/v1/notes/{external_ref}", json=dict(body))
        if r.status_code in (200, 201):
            return self._receipt(r)
        raise PermanentError(r.status_code)

    def find_note(self, tenant_id: str, external_ref: str) -> NoteReceipt | None:
        r = self._request("GET", tenant_id, f"/v1/notes/{external_ref}")
        if r.status_code == 404:
            return None
        if r.status_code == 200:
            return self._receipt(r)
        raise PermanentError(r.status_code)

    def events(
        self, tenant_id: str, *, cursor: str | None = None, limit: int = 200, cut: int | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        elif cut is not None:  # the vendor honors `cut` on the first page only
            params["cut"] = cut
        r = self._request("GET", tenant_id, "/v1/events", params=params)
        if r.status_code != 200 or len(r.content) > MAX_BYTES:
            raise PermanentError(r.status_code)
        try:
            return _Page.model_validate_json(r.content).model_dump()
        except ValidationError as e:
            raise PermanentError(r.status_code) from e
