"""AC-13: python -m tl_pipelines run|publish|rollback, configured from the environment only."""

import json

import pytest
from tl_pipelines.__main__ import main

from tests.pipelines.conftest import LATER

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-13")]


@pytest.fixture
def cli(seeded, pg, monkeypatch, capsys):
    url = pg.url("worker", pg.main).render_as_string(hide_password=False)
    root = seeded.store._root
    for k, v in {
        "APP_ENV": "test",
        "DEMO_AUTH": "enabled",
        "WORKER_DATABASE_URL": url,
        "OBJECT_STORE_ROOT": str(root),
        "WAREHOUSE_MODE": "postgres",
        "OBJECT_STORE_MODE": "fs",
    }.items():
        monkeypatch.setenv(k, v)

    def run(*argv: str) -> dict:
        assert main(list(argv)) == 0
        return json.loads(capsys.readouterr().out.strip().splitlines()[-1])

    return run


def test_run_then_publish_then_rollback(cli, seeded):
    old_sid = seeded.pointer()[1]
    staged = cli(
        "run",
        "--tenant",
        "t-north",
        "--brand",
        "br-north",
        "--as-of",
        LATER,
        "--known-through",
        LATER,
    )
    assert staged["published"] == {} and seeded.pointer()[0] == 1  # staged only
    out = cli("publish", "--tenant", "t-north", "--brand", "br-north", "--run-id", staged["run_id"])
    assert out["published"]["north-1"] == "published"
    assert seeded.pointer()[:2] == (2, staged["snapshots"]["north-1"])
    rb = cli(
        "rollback",
        "--tenant",
        "t-north",
        "--brand",
        "br-north",
        "--territory",
        "north-1",
        "--target-snapshot",
        old_sid,
        "--expected-generation",
        "2",
        "--reason",
        "cli test",
    )
    assert rb == {"result": "rolled_back"} and seeded.pointer()[:2] == (3, old_sid)


def test_run_with_publish_flag_resumes_by_run_id(cli, seeded):
    first = cli(
        "run",
        "--tenant",
        "t-north",
        "--brand",
        "br-north",
        "--as-of",
        LATER,
        "--known-through",
        LATER,
        "--publish",
    )
    assert first["published"]["north-1"] == "published"
    again = cli(
        "run",
        "--tenant",
        "t-north",
        "--brand",
        "br-north",
        "--as-of",
        LATER,
        "--known-through",
        LATER,
        "--resume",
        first["run_id"],
        "--publish",
    )
    assert again["snapshots"] == first["snapshots"]
    assert again["published"] == {"north-1": "already_current", "north-2": "already_current"}
