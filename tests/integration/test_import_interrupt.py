"""AC-10 (doc 07 section 3): an interrupted import never moves the checkpoint; a retry completes."""

import boto3
import pytest
from moto import mock_aws
from tl_platform.adapters.queue import SqsQueue
from tl_platform.config import Settings
from tl_worker.__main__ import main, provision
from tl_worker.importer import MAX_RECEIVES, run_once

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-10")]

JOB = "imp_t-north_crm_events_30"
OLD = (
    "INSERT INTO feed_checkpoints (tenant_id, brand_id, feed_id, feed_checkpoint_id, cut, "
    "completeness) VALUES ('t-north', 'br-north', 'crm_events', gen_random_uuid(), 7, 'complete')"
)
CHECKPOINT = "SELECT feed_checkpoint_id, cut, completeness FROM feed_checkpoints"


def go(rig) -> None:
    main(["enqueue-import", "--tenant", "t-north"], (rig.deps, rig.warehouse))
    main(["import-worker", "--once"], (rig.deps, rig.warehouse))


def test_crm_fault_mid_cut_leaves_checkpoint_and_retry_completes(rig):
    rig.sql(OLD)
    before = rig.sql(CHECKPOINT)
    main(["enqueue-import", "--tenant", "t-north"], (rig.deps, rig.warehouse))
    # page 1 answers, page 2 fails on every in-call retry (1 try + 4 retries)
    rig.faults(
        [
            {
                "match": {"path": "/v1/events", "nth": [2, 3, 4, 5, 6]},
                "action": {"type": "status", "status": 503},
            }
        ]
    )
    assert run_once(rig.deps) == ["failed"]

    assert rig.sql(CHECKPOINT) == before
    assert rig.one("SELECT count(*) FROM event_revisions") == 0
    assert rig.sql("SELECT state, error_class FROM import_jobs") == [("failed", "transient")]

    rig.clear_faults()
    go(rig)  # the scheduler enqueues the same cut: same job ID, which is claimed again
    assert rig.sql("SELECT state, attempts FROM import_jobs") == [("complete", 2)]
    assert rig.sql(
        "SELECT cut, completeness FROM feed_checkpoints WHERE feed_id = 'crm_events'"
    ) == [(30, "complete")]
    assert rig.one("SELECT count(*) FROM event_revisions") == 30


def test_failure_during_apply_rolls_everything_back(rig):
    rig.sql(
        "CREATE FUNCTION boom() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "RAISE EXCEPTION 'boom'; END $$"
    )
    rig.sql(
        "CREATE TRIGGER boom BEFORE INSERT ON feed_checkpoints FOR EACH ROW EXECUTE FUNCTION boom()"
    )
    go(rig)
    assert rig.sql("SELECT state, error_class FROM import_jobs") == [("failed", "unexpected")]
    for t in ("event_revisions", "provider_state", "outbox", "feed_checkpoints"):
        assert rig.one(f"SELECT count(*) FROM {t}") == 0  # nothing leaked out of the transaction

    rig.sql("DROP TRIGGER boom ON feed_checkpoints")
    go(rig)
    assert rig.one("SELECT count(*) FROM event_revisions") == 30
    assert rig.one("SELECT state FROM import_jobs") == "complete"


@mock_aws
def test_exhausted_job_lands_in_dlq(rig, monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "test")
    base = "https://sqs.us-east-1.amazonaws.com/123456789012/"
    s = Settings(
        _env_file=None,
        app_env="test",
        demo_auth="enabled",
        queue_mode="sqs",
        queue_url=base + "tl-import",
        dlq_url=base + "tl-import-dlq",
        aws_region="us-east-1",
    )
    provision(s)
    sqs = boto3.client("sqs", region_name="us-east-1")
    url = sqs.get_queue_url(QueueName="tl-import")["QueueUrl"]
    redrive = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["RedrivePolicy"])
    assert f'"maxReceiveCount": {MAX_RECEIVES}' in redrive["Attributes"]["RedrivePolicy"]
    sqs.set_queue_attributes(QueueUrl=url, Attributes={"VisibilityTimeout": "0"})  # redeliver now
    rig.deps.queue = SqsQueue(url, region="us-east-1")

    main(["enqueue-import", "--tenant", "t-north"], (rig.deps, rig.warehouse))
    rig.faults([{"match": {"path": "/v1/events"}, "action": {"type": "status", "status": 503}}])
    for _ in range(MAX_RECEIVES + 1):
        run_once(rig.deps)

    dlq = sqs.get_queue_url(QueueName="tl-import-dlq")["QueueUrl"]
    got = sqs.receive_message(QueueUrl=dlq).get("Messages", [])
    assert [JOB in m["Body"] for m in got] == [True]
    assert rig.sql("SELECT state, attempts FROM import_jobs") == [("failed", MAX_RECEIVES)]
