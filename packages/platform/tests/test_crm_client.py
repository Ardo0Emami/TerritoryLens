import httpx
import pytest
import respx
from tl_platform.adapters.crm import CrmHttpClient
from tl_platform.ports import AmbiguousOutcome, AuthExpired, PermanentError, TransientError

pytestmark = pytest.mark.adapters
URL = "http://crm.test/v1/notes/d-1"
OK = {
    "receipt_id": "r1",
    "external_ref": "d-1",
    "updated_at": "2026-01-06T10:00:00Z",
    "created": True,
    "extra": 1,
}


def client(
    sleeps: list[float], tokens: list[bool] | None = None, token=lambda t, refresh: "tok"
) -> CrmHttpClient:
    return CrmHttpClient("http://crm.test", token, sleep=sleeps.append, rand=lambda: 1.0)


def put(c: CrmHttpClient):
    return c.upsert_note("t-north", "d-1", {"text": "hi"})


@respx.mock
def test_success_returns_receipt_ignoring_unknown_fields() -> None:
    respx.put(URL).respond(201, json=OK)
    assert put(client([])) == {
        "receipt_id": "r1",
        "external_ref": "d-1",
        "remote_updated_at": "2026-01-06T10:00:00Z",
    }


@respx.mock
def test_429_retry_after_is_honoured_then_succeeds() -> None:
    sleeps: list[float] = []
    route = respx.put(URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(200, json=OK),
        ]
    )
    put(client(sleeps))
    assert route.call_count == 2
    assert sleeps == [pytest.approx(7.7)]  # 7 s + 10% jitter (rand pinned to 1.0)


@respx.mock
def test_retry_after_is_capped_at_60s() -> None:
    sleeps: list[float] = []
    respx.put(URL).mock(
        side_effect=[
            httpx.Response(503, headers={"Retry-After": "3600"}),
            httpx.Response(200, json=OK),
        ]
    )
    put(client(sleeps))
    assert sleeps == [pytest.approx(66.0)]


@respx.mock
def test_backoff_doubles_and_gives_up_after_four_retries() -> None:
    sleeps: list[float] = []
    route = respx.put(URL).respond(500)
    with pytest.raises(TransientError):
        put(client(sleeps))
    assert route.call_count == 5
    assert sleeps == [1.0, 2.0, 4.0, 8.0]


@respx.mock
@pytest.mark.parametrize("status", [400, 403, 409, 422])
def test_permanent_4xx_is_not_retried(status: int) -> None:
    route = respx.put(URL).respond(status)
    with pytest.raises(PermanentError) as e:
        put(client([]))
    assert e.value.status == status and route.call_count == 1


@respx.mock
def test_401_refreshes_credential_once_then_succeeds() -> None:
    seen: list[tuple[str, bool]] = []

    def tok(t: str, refresh: bool) -> str:
        seen.append((t, refresh))
        return "new" if refresh else "old"

    route = respx.put(URL).mock(side_effect=[httpx.Response(401), httpx.Response(200, json=OK)])
    put(client([], token=tok))
    assert seen == [("t-north", False), ("t-north", True)]
    assert route.calls.last.request.headers["authorization"] == "Bearer new"


@respx.mock
def test_second_401_is_auth_expired_without_further_calls() -> None:
    route = respx.put(URL).respond(401)
    with pytest.raises(AuthExpired):
        put(client([]))
    assert route.call_count == 2


@respx.mock
def test_read_timeout_after_retries_is_ambiguous_but_connect_error_is_transient() -> None:
    respx.put(URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(AmbiguousOutcome):
        put(client([]))
    respx.put(URL).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(TransientError):
        put(client([]))


@respx.mock
def test_find_note_404_is_none_and_malformed_body_is_permanent() -> None:
    respx.get(URL).respond(404)
    assert client([]).find_note("t-north", "d-1") is None
    respx.get(URL).respond(200, json={"receipt_id": "r1"})
    with pytest.raises(PermanentError):
        client([]).find_note("t-north", "d-1")


@respx.mock
def test_non_idempotent_write_is_never_resent_after_an_ambiguous_outcome() -> None:
    route = respx.post("http://crm.test/v1/notes").mock(side_effect=httpx.ReadTimeout("t"))
    c = CrmHttpClient("http://crm.test", sleep=lambda s: None, idempotent=False)
    with pytest.raises(AmbiguousOutcome):
        c.upsert_note("t-north", "d-1", {"external_ref": "d-1"})
    assert route.call_count == 1  # a blind retry could store a second note


@respx.mock
def test_non_idempotent_write_retries_only_what_was_not_processed() -> None:
    route = respx.post("http://crm.test/v1/notes").mock(
        side_effect=[httpx.Response(429), httpx.Response(201, json=OK)]
    )
    c = CrmHttpClient("http://crm.test", sleep=lambda s: None, idempotent=False)
    assert c.upsert_note("t-north", "d-1", {})["receipt_id"] == "r1"
    assert route.call_count == 2
    respx.post("http://crm.test/v1/notes").respond(500)  # processed or not: unknowable
    with pytest.raises(AmbiguousOutcome):
        c.upsert_note("t-north", "d-1", {})
