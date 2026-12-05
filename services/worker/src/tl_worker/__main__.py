"""Entry points: `python -m tl_worker provision | enqueue-import --tenant T | import-worker |
dispatcher [--once] | simulator [--once] | reconcile [--resend | --abandon] | redrive`."""

import argparse
import json
import logging
import sys
import time

from sqlalchemy import Engine
from tl_platform.adapters.clock import SystemClock
from tl_platform.config import Settings
from tl_platform.db import make_engine
from tl_platform.factory import (
    make_clock,
    make_crm,
    make_object_store,
    make_queue,
    make_warehouse,
)
from tl_platform.ports import WarehousePort

from tl_worker import outbox, simulator
from tl_worker.delivery import deliver_all
from tl_worker.importer import MAX_RECEIVES, VISIBILITY_S, ImportDeps, enqueue_import, run_once


def provision(s: Settings) -> None:
    """Create the DLQ, the import queue (visibility + redrive) and the artifact bucket.
    Plain boto3: LocalStack via AWS_ENDPOINT_URL; on AWS the same code runs without it."""
    import boto3

    sqs = boto3.client("sqs", region_name=s.aws_region, endpoint_url=s.aws_endpoint_url)
    s3 = boto3.client("s3", region_name=s.aws_region, endpoint_url=s.aws_endpoint_url)
    assert s.queue_url and s.dlq_url
    dlq = sqs.create_queue(QueueName=s.dlq_url.rsplit("/", 1)[1])["QueueUrl"]
    attrs = sqs.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])
    arn = attrs["Attributes"]["QueueArn"]
    sqs.create_queue(
        QueueName=s.queue_url.rsplit("/", 1)[1],
        Attributes={
            "VisibilityTimeout": str(VISIBILITY_S),
            "RedrivePolicy": json.dumps(
                {"deadLetterTargetArn": arn, "maxReceiveCount": MAX_RECEIVES}
            ),
        },
    )
    if s.artifact_bucket:
        try:
            # shortcut: us-east-1 form; other AWS regions need a LocationConstraint
            s3.create_bucket(Bucket=s.artifact_bucket)
        except s3.exceptions.BucketAlreadyOwnedByYou:
            pass


def redrive(s: Settings) -> int:
    """Move every message of the DLQ back to the import queue with its body (job ID) intact.
    Receive, send, delete: SQS StartMessageMoveTask is not usable on LocalStack 3.8 (the task
    fails after returning a handle), and this works the same on AWS. Returns the count moved."""
    import boto3

    assert s.dlq_url and s.queue_url
    sqs = boto3.client("sqs", region_name=s.aws_region, endpoint_url=s.aws_endpoint_url)
    moved = 0
    while msgs := sqs.receive_message(
        QueueUrl=s.dlq_url, MaxNumberOfMessages=10, WaitTimeSeconds=1
    ).get("Messages"):
        for m in msgs:
            sqs.send_message(QueueUrl=s.queue_url, MessageBody=m["Body"])  # send first: no loss
            sqs.delete_message(QueueUrl=s.dlq_url, ReceiptHandle=m["ReceiptHandle"])
            moved += 1
    return moved


def build(s: Settings) -> tuple[ImportDeps, WarehousePort]:
    assert s.worker_database_url, "WORKER_DATABASE_URL required"
    engine: Engine = make_engine(s.worker_database_url)
    # wall clock: the demo clock belongs to the API process
    deps = ImportDeps(engine, make_crm(s), make_object_store(s), make_queue(s), SystemClock().now)
    return deps, make_warehouse(s)


def build_dispatcher(s: Settings) -> outbox.Dispatcher:
    assert s.worker_database_url, "WORKER_DATABASE_URL required"
    engine: Engine = make_engine(s.worker_database_url)
    # leases and backoff run on the wall clock; the recheck uses the demo clock when one is shared
    return outbox.Dispatcher(engine, make_crm(s), SystemClock().now, make_clock(s).now)


def main(
    argv: list[str],
    built: tuple[ImportDeps, WarehousePort] | None = None,
    settings: Settings | None = None,
    dispatcher: outbox.Dispatcher | None = None,
) -> int:
    ap = argparse.ArgumentParser(prog="tl_worker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("provision")
    sub.add_parser("redrive")
    sub.add_parser("deliver-warehouse")
    sub.add_parser("enqueue-import").add_argument("--tenant", required=True)
    sub.add_parser("import-worker").add_argument("--once", action="store_true")
    sub.add_parser("dispatcher").add_argument("--once", action="store_true")
    sub.add_parser("simulator").add_argument("--once", action="store_true")
    rc = sub.add_parser("reconcile")
    rc.add_argument("--resend", action="store_true", help="unknown and not found: send again")
    rc.add_argument("--abandon", action="store_true", help="unknown and not found: mark failed")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    s = settings or Settings()
    if a.cmd == "provision":
        provision(s)
        return 0
    if a.cmd == "redrive":
        print(redrive(s))
        return 0
    if a.cmd == "simulator":
        assert s.worker_database_url, "WORKER_DATABASE_URL required"
        sim = simulator.Simulator(make_engine(s.worker_database_url), SystemClock().now)
        while True:
            if not simulator.run_once(sim):
                if a.once:
                    return 0
                time.sleep(1)
    if a.cmd in ("dispatcher", "reconcile"):
        disp = dispatcher or build_dispatcher(s)
        if a.cmd == "reconcile":
            print(
                outbox.reconcile(disp, "resend" if a.resend else "abandon" if a.abandon else None)
            )
            return 0
        while True:
            if not outbox.run_once(disp):
                if a.once:
                    return 0
                time.sleep(2)
    d, wh = built or build(s)
    if a.cmd == "enqueue-import":
        print(enqueue_import(d, a.tenant))
    elif a.cmd == "deliver-warehouse":
        print(deliver_all(d.engine, wh, d.now()))
    else:
        while True:
            results = run_once(d)
            deliver_all(d.engine, wh, d.now())  # also drains rows whose first attempt failed
            if a.once:
                return 0
            if not results:
                time.sleep(2)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
