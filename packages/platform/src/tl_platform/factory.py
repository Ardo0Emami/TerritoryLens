"""One factory per port. Nothing here (or in the adapters) touches the network at construction."""

from datetime import UTC, datetime
from pathlib import Path

import httpx

from tl_platform.adapters.clock import DemoClock, SystemClock
from tl_platform.adapters.crm import CrmHttpClient
from tl_platform.adapters.identity import DemoIdentityVerifier, OidcIdentityVerifier
from tl_platform.adapters.objectstore import FsObjectStore, S3ObjectStore
from tl_platform.adapters.queue import MemoryQueue, SqsQueue
from tl_platform.adapters.scoring import InProcessScoringAdapter, LambdaScoringAdapter
from tl_platform.adapters.warehouse import (
    PostgresWarehouse,
    SnowflakeWarehouse,
    snowflake_connector,
)
from tl_platform.config import Settings
from tl_platform.ports import (
    AuthExpired,
    Clock,
    CrmClientPort,
    IdentityVerifier,
    ObjectStorePort,
    QueuePort,
    ScoringPort,
    WarehousePort,
)


def make_clock(s: Settings) -> Clock:
    return DemoClock(datetime.now(UTC), s.demo_clock_file) if s.demo_controls else SystemClock()


def make_identity(s: Settings) -> IdentityVerifier:
    if s.auth_mode == "oidc":
        assert s.oidc_audience is not None
        return OidcIdentityVerifier(s.oidc_issuers, s.oidc_audience)
    return DemoIdentityVerifier()


def make_scorer(s: Settings) -> ScoringPort:
    if s.scorer_mode == "lambda":
        assert s.scorer_lambda_alias_arn is not None
        return LambdaScoringAdapter(s.scorer_lambda_alias_arn, s.scorer_timeout_ms, s.aws_region)
    return InProcessScoringAdapter()


def make_queue(s: Settings) -> QueuePort:
    if s.queue_mode == "sqs":
        assert s.queue_url is not None
        return SqsQueue(s.queue_url, s.aws_endpoint_url, s.aws_region)
    return MemoryQueue()


def make_object_store(s: Settings) -> ObjectStorePort:
    if s.object_store_mode == "s3":
        assert s.artifact_bucket is not None
        return S3ObjectStore(s.artifact_bucket, s.aws_endpoint_url, s.aws_region)
    return FsObjectStore(s.object_store_root)


def make_warehouse(s: Settings) -> WarehousePort:
    if s.warehouse_mode == "snowflake":
        assert s.snowflake_account and s.snowflake_user
        pw = s.snowflake_password.get_secret_value() if s.snowflake_password else None
        return SnowflakeWarehouse(
            snowflake_connector(
                s.snowflake_account,
                s.snowflake_user,
                pw,
                s.snowflake_database,
                s.snowflake_warehouse,
            ),
            s.snowflake_stage,
            s.snowflake_storage_integration,
            f"s3://{s.artifact_bucket}/" if s.artifact_bucket else None,
        )
    url = s.worker_database_url or s.database_url  # warehouse.events is worker-only (RLS grants)
    if url is None:
        raise ValueError("WORKER_DATABASE_URL or DATABASE_URL required for WAREHOUSE_MODE=postgres")
    return PostgresWarehouse(url)


def make_crm(s: Settings) -> CrmClientPort:
    ref = s.crm_auth_secret_ref

    def token(
        tenant_id: str, refresh: bool
    ) -> str | None:  # re-read on every call so refresh sees rotated secrets
        return Path(ref).read_text().strip() if ref else None

    if s.crm_client_secret:  # production-shaped CRM: client-credentials grant per tenant
        secret, cache = s.crm_client_secret.get_secret_value(), {}

        def token(tenant_id: str, refresh: bool) -> str | None:  # noqa: F811
            if refresh or tenant_id not in cache:
                r = httpx.post(
                    f"{s.crm_base_url}/oauth/token",
                    json={"client_id": tenant_id, "client_secret": secret},
                    timeout=15,
                )
                if r.status_code != 200:
                    raise AuthExpired
                cache[tenant_id] = r.json()["access_token"]
            return cache[tenant_id]

    return CrmHttpClient(s.crm_base_url, token, idempotent=s.crm_note_idempotent)
