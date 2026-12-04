"""AC-18 (part): production is an env change only; builds cloud adapters with zero network."""

import socket
from pathlib import Path

import pytest
from pydantic import ValidationError
from tl_platform import factory
from tl_platform.adapters.crm import CrmHttpClient
from tl_platform.adapters.identity import DemoIdentityVerifier, OidcIdentityVerifier
from tl_platform.adapters.objectstore import FsObjectStore, S3ObjectStore
from tl_platform.adapters.queue import MemoryQueue, SqsQueue
from tl_platform.adapters.scoring import InProcessScoringAdapter, LambdaScoringAdapter
from tl_platform.adapters.warehouse import PostgresWarehouse, SnowflakeWarehouse
from tl_platform.config import Settings

pytestmark = pytest.mark.adapters
ROOT = Path(__file__).resolve().parents[3]


def settings(file: str, **over: str) -> Settings:
    return Settings(_env_file=ROOT / file, **over)  # type: ignore[call-arg]


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: object, **k: object) -> None:
        raise AssertionError("network access")

    monkeypatch.setattr(socket.socket, "connect", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for k in [
        k
        for k in os.environ
        if k.split("_")[0]
        in {"APP", "AUTH", "DEMO", "SCORER", "QUEUE", "OBJECT", "WAREHOUSE", "OIDC", "AWS"}
    ]:
        monkeypatch.delenv(k)


@pytest.mark.ac("AC-18")
def test_production_env_file_selects_every_cloud_adapter_without_network(no_network: None) -> None:
    s = settings(".env.production.example")
    assert s.app_env == "production"
    assert isinstance(factory.make_identity(s), OidcIdentityVerifier)
    assert isinstance(factory.make_scorer(s), LambdaScoringAdapter)
    assert isinstance(factory.make_queue(s), SqsQueue)
    assert isinstance(factory.make_object_store(s), S3ObjectStore)
    assert isinstance(factory.make_warehouse(s), SnowflakeWarehouse)
    assert isinstance(factory.make_crm(s), CrmHttpClient)


def test_local_env_file_selects_local_adapters() -> None:
    s = settings(
        ".env.example", warehouse_mode="postgres", database_url="postgresql+psycopg://x@h/db"
    )
    assert isinstance(factory.make_identity(s), DemoIdentityVerifier)
    assert isinstance(factory.make_scorer(s), InProcessScoringAdapter)
    assert isinstance(factory.make_queue(s), MemoryQueue)
    assert isinstance(factory.make_object_store(s), FsObjectStore)
    assert isinstance(factory.make_warehouse(s), PostgresWarehouse)


@pytest.mark.ac("AC-18")
@pytest.mark.parametrize(
    "over",
    [
        {"auth_mode": "demo", "demo_auth": "enabled"},
        {"demo_auth": "enabled"},
        {"scorer_fault": "timeout"},
        {"demo_controls": "true"},
        {"demo_clock_file": "/democlock/now"},
    ],
)
def test_production_refuses_demo_and_fault_controls(over: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="production"):
        settings(".env.production.example", **over)


def test_demo_mode_requires_explicit_demo_auth() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="test", auth_mode="demo")  # type: ignore[call-arg]


def test_cloud_mode_without_its_required_value_fails_fast() -> None:
    with pytest.raises(ValidationError, match="QUEUE_URL"):
        Settings(
            _env_file=None, app_env="test", auth_mode="demo", demo_auth="enabled", queue_mode="sqs"
        )  # type: ignore[call-arg]
