"""The real tl_platform CrmHttpClient against the mock app, in process."""

import httpx
from fastapi.testclient import TestClient
from tl_crm_mock.app import create_app
from tl_platform.adapters.crm import CrmHttpClient

CTL = {"X-Control-Token": "ctl"}


class _AppTransport(httpx.BaseTransport):
    def __init__(self, tc: TestClient) -> None:
        self.tc = tc

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        r = self.tc.request(
            request.method, str(request.url), headers=request.headers, content=request.read()
        )
        return httpx.Response(r.status_code, headers=r.headers, content=r.content)


def make() -> tuple[TestClient, CrmHttpClient, list[float], list[bool]]:
    tc = TestClient(
        create_app(app_env="test", controls=True, control_token="ctl", client_secret="s")
    )
    sleeps: list[float] = []
    refreshes: list[bool] = []
    cache: dict[str, str] = {}

    def get_token(tenant: str, refresh: bool) -> str:
        refreshes.append(refresh)
        if refresh or tenant not in cache:
            r = tc.post("/oauth/token", json={"client_id": tenant, "client_secret": "s"})
            cache[tenant] = r.json()["access_token"]
        return cache[tenant]

    client = CrmHttpClient(
        "http://testserver",
        get_token,
        transport=_AppTransport(tc),
        sleep=sleeps.append,
        rand=lambda: 0.0,
    )
    return tc, client, sleeps, refreshes


def test_429_retry_after_then_success():
    tc, client, sleeps, _ = make()
    rules = [
        {
            "match": {"method": "PUT", "path": "/v1/notes/*", "nth": [1]},
            "action": {"type": "status", "status": 429, "headers": {"Retry-After": "2"}},
        }
    ]
    tc.put("/_faults", json={"rules": rules}, headers=CTL)
    r = client.upsert_note("t-north", "d-1", {"text": "hi"})
    assert sleeps == [2.0] and r["external_ref"] == "d-1" and r["receipt_id"] == "rcpt-1"
    assert client.find_note("t-north", "d-1") == r
    assert client.find_note("t-north", "nope") is None


def test_401_refreshes_token_once_then_succeeds():
    tc, client, sleeps, refreshes = make()
    rules = [
        {
            "match": {"method": "PUT", "path": "/v1/notes/*", "nth": [1]},
            "action": {"type": "expire_auth"},
        }
    ]
    tc.put("/_faults", json={"rules": rules}, headers=CTL)
    r = client.upsert_note("t-north", "d-1", {"text": "hi"})
    assert r["receipt_id"] == "rcpt-1" and refreshes == [False, True] and sleeps == []
