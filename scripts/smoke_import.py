"""Compose-level import smoke (runs in the toolbox, on the Compose network).

Own throwaway database + own queues, so the demo data is untouched: LocalStack (SQS, S3) and
crm_mock come from Compose; the worker is the real `python -m tl_worker import-worker` process.
Exits 0 only when the t-south checkpoint reaches the vendor cut (6 events) and they reach the
warehouse.
"""

import os
import subprocess
import sys
import time

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

DB = "tl_smoke_import"
EVENTS = 6  # golden t-south: 6 event revisions, vendor cut 6


def url(var: str, db: str) -> str:
    return make_url(os.environ[var]).set(database=db).render_as_string(hide_password=False)


def run(env: dict[str, str], *args: str) -> str:
    return subprocess.run(
        [sys.executable, "-m", "tl_worker", *args],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def main() -> int:
    admin = create_engine(url("MIGRATION_DATABASE_URL", "postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)"))
        c.execute(text(f"CREATE DATABASE {DB}"))
    cfg = Config("packages/platform/alembic.ini")
    cfg.attributes["url"] = make_url(url("MIGRATION_DATABASE_URL", DB))
    command.upgrade(cfg, "head")
    owner = create_engine(url("MIGRATION_DATABASE_URL", DB))
    import yaml

    south = yaml.safe_load(open("tests/fixtures/golden.yaml"))["tenants"]["t-south"]
    ids = sorted({p for ps in south["territories"].values() for p in ps})
    with owner.begin() as c:
        c.execute(text("SELECT set_config('app.tenant_id', 't-south', true)"))
        c.execute(text("INSERT INTO tenants VALUES ('t-south', 't-south')"))
        c.execute(text("INSERT INTO brands VALUES ('t-south', :b, :b)"), {"b": south["brand"]})
        for p in ids:
            c.execute(
                text(
                    "INSERT INTO providers (tenant_id, provider_id, display_name) "
                    "VALUES ('t-south', :p, 'x')"
                ),
                {"p": p},
            )
    env = {
        **os.environ,
        "WORKER_DATABASE_URL": url("WORKER_DATABASE_URL", DB),
        "QUEUE_URL": "http://localstack:4566/000000000000/tl-smoke-import",
        "DLQ_URL": "http://localstack:4566/000000000000/tl-smoke-import-dlq",
        "OBJECT_STORE_MODE": "s3",
        "QUEUE_MODE": "sqs",
        "ARTIFACT_BUCKET": "tl-artifacts",
        "AWS_ENDPOINT_URL": "http://localstack:4566",
        "AWS_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "test",
        "AWS_SECRET_ACCESS_KEY": "test",
        "CRM_BASE_URL": "http://crm_mock:8081",
        "CRM_CLIENT_SECRET": os.environ.get("CRM_MOCK_CLIENT_SECRET", "dev-crm-client-secret"),
        "APP_ENV": "demo",
        "DEMO_AUTH": "enabled",
    }
    run(env, "provision")
    worker = subprocess.Popen([sys.executable, "-m", "tl_worker", "import-worker"], env=env)
    try:
        print("enqueued", run(env, "enqueue-import", "--tenant", "t-south"))
        wm = create_engine(url("WORKER_DATABASE_URL", DB))
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            with wm.begin() as c:
                c.execute(text("SELECT set_config('app.tenant_id', 't-south', true)"))
                cp = c.execute(
                    text(
                        "SELECT cut, completeness FROM feed_checkpoints "
                        "WHERE feed_id = 'crm_events'"
                    )
                ).first()
                synced = c.execute(
                    text("SELECT count(*) FROM outbox WHERE state = 'synced'")
                ).scalar_one()
            if cp == (EVENTS, "complete") and synced == EVENTS:
                print(f"PASS: checkpoint cut={cp[0]} {cp[1]}, {synced} events in the warehouse")
                return 0
            time.sleep(2)
        print("FAIL: checkpoint did not advance in 90 s", cp, file=sys.stderr)
        return 1
    finally:
        worker.terminate()
        worker.wait(timeout=10)
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)"))


if __name__ == "__main__":
    sys.exit(main())
