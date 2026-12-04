"""One contract per port, run against every adapter that can run without cloud credentials."""

import io
import json
import os
from datetime import UTC, datetime, timedelta

import boto3
import jwt
import pytest
from botocore.exceptions import ReadTimeoutError
from cryptography.hazmat.primitives.asymmetric import rsa
from moto import mock_aws
from tl_platform.adapters.clock import DemoClock, SystemClock
from tl_platform.adapters.identity import DemoIdentityVerifier, OidcIdentityVerifier
from tl_platform.adapters.objectstore import FsObjectStore, S3ObjectStore
from tl_platform.adapters.queue import MemoryQueue, SqsQueue
from tl_platform.adapters.scoring import InProcessScoringAdapter, LambdaScoringAdapter, handle_score
from tl_platform.adapters.warehouse import PostgresWarehouse
from tl_platform.ports import ObjectExists, ScorerTimeout, ScorerUnavailable, Unauthenticated

pytestmark = pytest.mark.adapters
ISS, AUD = "https://idp.test/", "tl-api"


@pytest.fixture(autouse=True)
def _aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


# ---- queue -------------------------------------------------------------------------------------
@pytest.fixture(params=["memory", "sqs"])
def queue(request: pytest.FixtureRequest):
    if request.param == "memory":
        yield MemoryQueue()
        return
    with mock_aws():
        url = boto3.client("sqs").create_queue(QueueName="q")["QueueUrl"]
        yield SqsQueue(url)


def test_queue_delivers_in_order_then_acked_message_is_gone(queue) -> None:
    queue.send("a")
    got = queue.receive()
    assert [m.body for m in got] == ["a"]
    queue.ack(got[0].receipt)
    assert queue.receive() == []


def test_queue_empty_receive_returns_nothing(queue) -> None:
    assert queue.receive() == []


# ---- object store ------------------------------------------------------------------------------
@pytest.fixture(params=["fs", "s3"])
def store(request: pytest.FixtureRequest, tmp_path):
    if request.param == "fs":
        yield FsObjectStore(str(tmp_path))
        return
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket="tl-test")
        yield S3ObjectStore("tl-test")


def test_store_roundtrip_and_prefix_listing(store) -> None:
    store.put("tenant=t-north/run=1/manifest.json", b"{}")
    store.put("tenant=t-south/run=1/manifest.json", b"[]")
    assert store.get("tenant=t-north/run=1/manifest.json") == b"{}"
    assert store.list("tenant=t-north/") == ["tenant=t-north/run=1/manifest.json"]


def test_store_is_write_once(store) -> None:
    store.put("k", b"1")
    with pytest.raises(ObjectExists):
        store.put("k", b"2")
    assert store.get("k") == b"1"


def test_store_missing_key(store) -> None:
    with pytest.raises(KeyError):
        store.get("nope")


def test_fs_store_rejects_path_escape(tmp_path) -> None:
    with pytest.raises(ValueError):
        FsObjectStore(str(tmp_path)).put("../x", b"1")


# ---- identity ----------------------------------------------------------------------------------
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _Jwks:
    def __init__(self, key) -> None:
        self._k = key

    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": self._k.public_key()})


def token(key=_KEY, iss=ISS, aud=AUD, exp_in=timedelta(minutes=5)) -> str:
    exp = datetime.now(UTC) + exp_in
    return jwt.encode({"sub": "u1", "iss": iss, "aud": aud, "exp": exp}, key, algorithm="RS256")


def oidc() -> OidcIdentityVerifier:
    return OidcIdentityVerifier([ISS], AUD, {ISS: _Jwks(_KEY)})


@pytest.fixture(params=["demo", "oidc"])
def identity(request: pytest.FixtureRequest):
    if request.param == "demo":
        return DemoIdentityVerifier(), {"X-Demo-Principal": "demo-rep"}, "demo-rep"
    return oidc(), {"Authorization": f"Bearer {token()}"}, "u1"


def test_identity_accepts_valid_credential(identity) -> None:
    verifier, headers, subject = identity
    assert verifier.verify(headers).subject == subject


def test_identity_rejects_missing_credential(identity) -> None:
    with pytest.raises(Unauthenticated):
        identity[0].verify({})


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(
            lambda: token(key=rsa.generate_private_key(public_exponent=65537, key_size=2048)),
            id="bad-signature",
        ),
        pytest.param(lambda: token(iss="https://evil.test/"), id="wrong-issuer"),
        pytest.param(lambda: token(aud="other"), id="wrong-audience"),
        pytest.param(lambda: token(exp_in=timedelta(minutes=-5)), id="expired"),
        pytest.param(
            lambda: jwt.encode({"sub": "u", "iss": ISS, "aud": AUD}, "k" * 32, algorithm="HS256"),
            id="hs256",
        ),
    ],
)
def test_oidc_rejects(bad) -> None:
    with pytest.raises(Unauthenticated):
        oidc().verify({"Authorization": f"Bearer {bad()}"})


# ---- scoring -----------------------------------------------------------------------------------
GOLDEN_REQ = {
    "schema_version": 1,
    "features": {"interest_bp": 8000, "follow_up_due_bp": 5000, "coverage_gap_bp": 10000},
}


class _FakeLambda:
    def __init__(self, fail=None, function_error=None) -> None:
        self.fail, self.function_error = fail, function_error

    def invoke(self, FunctionName, Payload):  # noqa: N803 - boto3 signature
        if self.fail:
            raise self.fail
        out = {"Payload": io.BytesIO(json.dumps(handle_score(json.loads(Payload))).encode())}
        return out | ({"FunctionError": self.function_error} if self.function_error else {})


@pytest.fixture(params=["in_process", "lambda"])
def scorer(request: pytest.FixtureRequest):
    if request.param == "in_process":
        return InProcessScoringAdapter()
    return LambdaScoringAdapter("arn:aws:lambda:r:1:function:f:live", 2000, client=_FakeLambda())


def test_scorer_returns_golden_1042_result(scorer) -> None:
    r = scorer.score(GOLDEN_REQ)
    assert (r["index"], r["raw_micro"]) == (73, 72_500_000)
    assert [c["micro"] for c in r["contributions"]] == [40_000_000, 17_500_000, 15_000_000]


def test_scorer_rejects_out_of_range_feature(scorer) -> None:
    bad = {"schema_version": 1, "features": GOLDEN_REQ["features"] | {"interest_bp": 10001}}
    with pytest.raises(ScorerUnavailable):
        scorer.score(bad)


def test_lambda_timeout_and_function_error_map_to_scorer_errors() -> None:
    arn = "arn:aws:lambda:r:1:function:f:live"
    timeout = ReadTimeoutError(endpoint_url="x")
    with pytest.raises(ScorerTimeout):
        LambdaScoringAdapter(arn, 2000, client=_FakeLambda(fail=timeout)).score(GOLDEN_REQ)
    with pytest.raises(ScorerUnavailable):
        LambdaScoringAdapter(arn, 2000, client=_FakeLambda(function_error="Unhandled")).score(
            GOLDEN_REQ
        )


# ---- clock -------------------------------------------------------------------------------------
def test_system_clock_is_utc_now() -> None:
    assert abs(SystemClock().now() - datetime.now(UTC)) < timedelta(seconds=5)


def test_demo_clock_is_settable_and_utc_only() -> None:
    c = DemoClock(datetime(2026, 1, 5, 12, tzinfo=UTC))
    c.advance(timedelta(hours=22))
    assert c.now() == datetime(2026, 1, 6, 10, tzinfo=UTC)
    with pytest.raises(ValueError):
        c.set(datetime(2026, 1, 6, 10))


# ---- warehouse ---------------------------------------------------------------------------------
@pytest.fixture(params=[pytest.param("postgres", marks=pytest.mark.integration)])
def warehouse(request: pytest.FixtureRequest):
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini")), "head")
    wh = PostgresWarehouse(os.environ["MIGRATION_DATABASE_URL"])
    with wh._eng().begin() as c:  # noqa: SLF001 - cleanup only
        from sqlalchemy import text

        c.execute(text("TRUNCATE warehouse.events"))
    return wh


def row(tenant: str, rev: int, **payload):
    return {"tenant_id": tenant, "event_id": "e-1042-1", "revision": rev, "payload": payload}


def test_warehouse_upsert_is_idempotent_and_replaces_same_revision(warehouse) -> None:
    warehouse.upsert_events([row("t-north", 1, v=1)])
    warehouse.upsert_events([row("t-north", 1, v=2), row("t-north", 2, v=3)])
    assert [(r["revision"], r["payload"]) for r in warehouse.events("t-north")] == [
        (1, {"v": 2}),
        (2, {"v": 3}),
    ]


def test_warehouse_reads_are_tenant_scoped(warehouse) -> None:
    warehouse.upsert_events([row("t-north", 1, v=1), row("t-south", 1, v=9)])
    assert [r["payload"] for r in warehouse.events("t-south")] == [{"v": 9}]
