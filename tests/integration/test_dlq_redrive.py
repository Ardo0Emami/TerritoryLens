"""AC-10/11 (operator path): `tl_worker redrive` moves dead-lettered import messages back to the
import queue with their bodies (job IDs) intact. Runs against LocalStack (moto has no message-move
task); skipped when S3_CONTRACT_ENDPOINT (LocalStack URL, set in the toolbox) is unset."""

import os
import time
import uuid

import boto3
import pytest
from tl_platform.config import Settings
from tl_worker.__main__ import main, provision

ENDPOINT = os.environ.get("S3_CONTRACT_ENDPOINT")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.ac("AC-10"),
    pytest.mark.skipif(not ENDPOINT, reason="S3_CONTRACT_ENDPOINT unset: LocalStack not available"),
]


def test_redrive_returns_dead_lettered_jobs_with_the_same_body(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "test")
    name = f"tl-redrive-{uuid.uuid4().hex[:8]}"
    base = f"{ENDPOINT}/000000000000/"
    s = Settings(
        _env_file=None,
        app_env="test",
        demo_auth="enabled",
        queue_mode="sqs",
        queue_url=base + name,
        dlq_url=base + name + "-dlq",
        aws_region="us-east-1",
        aws_endpoint_url=ENDPOINT,
    )
    provision(s)
    sqs = boto3.client("sqs", region_name="us-east-1", endpoint_url=ENDPOINT)
    body = '{"job_id": "imp_t-north_crm_events_30"}'
    sqs.send_message(QueueUrl=s.dlq_url, MessageBody=body)
    assert main(["redrive"], settings=s) == 0
    got: list = []
    deadline = time.monotonic() + 20
    while not got and time.monotonic() < deadline:
        got = sqs.receive_message(QueueUrl=s.queue_url, WaitTimeSeconds=1).get("Messages", [])
    assert [m["Body"] for m in got] == [body]
