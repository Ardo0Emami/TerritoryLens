"""Entry points: `python -m tl_worker provision | enqueue-import --tenant T | import-worker`."""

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
    make_crm,
    make_object_store,
    make_queue,
    make_warehouse,
)
from tl_platform.ports import WarehousePort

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


def build(s: Settings) -> tuple[ImportDeps, WarehousePort]:
    assert s.worker_database_url, "WORKER_DATABASE_URL required"
    engine: Engine = make_engine(s.worker_database_url)
    # wall clock: the demo clock belongs to the API process
    deps = ImportDeps(engine, make_crm(s), make_object_store(s), make_queue(s), SystemClock().now)
    return deps, make_warehouse(s)


def main(
    argv: list[str],
    built: tuple[ImportDeps, WarehousePort] | None = None,
    settings: Settings | None = None,
) -> int:
    ap = argparse.ArgumentParser(prog="tl_worker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("provision")
    sub.add_parser("deliver-warehouse")
    sub.add_parser("enqueue-import").add_argument("--tenant", required=True)
    sub.add_parser("import-worker").add_argument("--once", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    s = settings or Settings()
    if a.cmd == "provision":
        provision(s)
        return 0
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
