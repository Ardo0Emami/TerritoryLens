"""AC-12 (S3 contract): export, manifest, validation and a published run work through the `s3`
ObjectStorePort adapter built by the factory, against LocalStack. The adapter is the AWS code path;
only AWS_ENDPOINT_URL differs. Live AWS stays UNRUN (no credentials). Skipped when
S3_CONTRACT_ENDPOINT is unset (the Compose toolbox sets it and starts `localstack`)."""

import os
import uuid

import boto3
import pytest
from tl_pipelines.manifest import ManifestRejected
from tl_platform.adapters.objectstore import put_once
from tl_platform.config import Settings
from tl_platform.factory import make_object_store
from tl_platform.ports import ObjectExists

ENDPOINT = os.environ.get("S3_CONTRACT_ENDPOINT")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.ac("AC-12"),
    pytest.mark.skipif(not ENDPOINT, reason="S3_CONTRACT_ENDPOINT unset: LocalStack not available"),
]
REGION = "us-east-1"


@pytest.fixture
def s3():  # type: ignore[no-untyped-def]
    c = boto3.client(
        "s3",
        region_name=REGION,
        endpoint_url=ENDPOINT,
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    bucket = f"tl-contract-{uuid.uuid4().hex[:12]}"
    c.create_bucket(Bucket=bucket)
    yield c, bucket
    for p in c.get_paginator("list_objects_v2").paginate(Bucket=bucket):
        for o in p.get("Contents", []):
            c.delete_object(Bucket=bucket, Key=o["Key"])
    c.delete_bucket(Bucket=bucket)


@pytest.fixture
def store(s3, monkeypatch):  # type: ignore[no-untyped-def]
    """Overrides the filesystem `store` of conftest: the real factory, credentials from the env."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    cfg = Settings(
        _env_file=None,
        app_env="test",
        object_store_mode="s3",
        artifact_bucket=s3[1],
        aws_endpoint_url=ENDPOINT,
        aws_region=REGION,
    )
    return make_object_store(cfg)


def test_put_is_write_once_get_misses_raise_and_list_filters_by_prefix(store):  # type: ignore[no-untyped-def]
    store.put("tenant=a/run=1/x", b"one")
    store.put("tenant=b/run=1/x", b"other")
    with pytest.raises(ObjectExists):
        store.put("tenant=a/run=1/x", b"two")
    assert store.get("tenant=a/run=1/x") == b"one"  # never replaced
    assert put_once(store, "tenant=a/run=1/x", b"one") is False  # identical retry is harmless
    with pytest.raises(ObjectExists):
        put_once(store, "tenant=a/run=1/x", b"two")
    with pytest.raises(KeyError):
        store.get("tenant=a/run=1/missing")
    assert store.list("tenant=a/") == ["tenant=a/run=1/x"]


def test_exported_run_validates_from_s3_and_resume_replaces_nothing(run_export, store):  # type: ignore[no-untyped-def]
    r = run_export()
    v = r.validate()
    assert (v.events.num_rows, v.population.num_rows) == (9, 3)
    keys = store.list("")
    before = {k: store.get(k) for k in keys}
    assert run_export().manifest == r.manifest  # same run_id: resume
    assert {k: store.get(k) for k in store.list("")} == before


def test_a_tampered_s3_object_is_rejected_by_the_validator(run_export, s3):  # type: ignore[no-untyped-def]
    r = run_export()
    key = r.manifest.objects[0].key
    client, bucket = s3
    body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
    client.put_object(Bucket=bucket, Key=key, Body=body + b"x")  # out-of-band overwrite
    with pytest.raises(ManifestRejected) as e:
        r.validate()
    assert (e.value.code, e.value.keys) == ("TAMPERED", [key])


def test_the_demo_seed_publishes_through_s3(pg, store):  # type: ignore[no-untyped-def]
    from sqlalchemy import text
    from tl_api.seed import seed
    from tl_platform.db import make_engine, tenant_tx

    admin = make_engine(pg.url("migrator", pg.main))
    try:
        seed(admin, reset=True, store=store)
        with tenant_tx(admin, "t-north") as c:
            gen = c.execute(
                text("SELECT generation FROM snapshot_pointer WHERE territory_id = 'north-1'")
            ).scalar_one()
    finally:
        admin.dispose()
    keys = store.list("tenant=t-north/")
    assert gen == 1
    assert any(k.endswith("/manifest.json") for k in keys)
    assert any(k.endswith("/_evidence/parity_report.json") for k in keys)
