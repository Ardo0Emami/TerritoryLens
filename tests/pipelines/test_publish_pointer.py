# ruff: noqa: E501
"""AC-13 (publication): staged -> validated -> pointer CAS; one winner; no regression; failures keep the pointer."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from tl_pipelines import publish as pub
from tl_pipelines.manifest import Manifest
from tl_pipelines.run import ParityFailed

from tests.pipelines.conftest import MON

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-13")]


def test_demo_seed_builds_the_monday_snapshot_through_the_pipeline(seeded):
    gen, sid, cut, digest = seeded.pointer()
    assert gen == 1 and digest.startswith("sha256:") and digest != "sha256:local-seed"
    assert seeded.ranks(sid)[1042] == (3, 73)
    assert seeded.ranks(sid)[1077] == (4, 73)  # tie at 73, higher id second
    cov = seeded.sql("SELECT coverage FROM snapshots WHERE snapshot_id = CAST(:s AS uuid)", s=sid)[
        0
    ][0]
    assert (
        cov["population"] == 9 and cov["ranked"] == 7 and cov["parity_digest"].startswith("sha256:")
    )
    keys = [k for k in seeded.store.list("tenant=t-north/") if "/_evidence/" in k]
    assert {k.rsplit("/", 1)[1] for k in keys} == {
        "duckdb_explain_analyze.txt",
        "datafusion_plans.txt",
        "row_counts.json",
        "parity_report.json",
        "engines.json",
    }
    report = json.loads(seeded.store.get(next(k for k in keys if k.endswith("parity_report.json"))))
    assert report["status"] == "pass" and report["providers_compared"] == 11


def test_next_release_publishes_the_next_generation_and_audits_it(seeded):
    r = seeded.release()
    assert r.published == {"north-1": "published", "north-2": "published"}
    gen, sid, *_ = seeded.pointer()
    assert (gen, sid) == (2, r.snapshots["north-1"])
    assert seeded.ranks(sid)[1120][0] == 2
    a = seeded.sql(
        "SELECT details FROM audit_log WHERE action = 'snapshot.publish' AND subject_id = :s", s=sid
    )
    assert a[0][0]["prior_generation"] == 1 and a[0][0]["new_generation"] == 2


def test_exact_reapply_is_a_no_op(seeded):
    r = seeded.release()
    before = seeded.sql("SELECT count(*) FROM audit_log")[0][0]
    again = pub.publish(
        seeded.worker,
        tenant_id="t-north",
        brand_id="br-north",
        snapshots=r.snapshots,
        expected={"north-1": 1, "north-2": 1},
        now=__import__("datetime").datetime.now(__import__("datetime").UTC),
    )
    assert again == {"north-1": "already_current", "north-2": "already_current"}
    assert seeded.pointer()[0] == 2
    assert seeded.sql("SELECT count(*) FROM audit_log")[0][0] == before


def test_a_delayed_older_job_cannot_regress_the_generation(seeded):
    old = seeded.release(publish=False)  # started at generation 1
    winner = seeded.release(publish=True)  # a newer release lands first
    with pytest.raises(pub.StaleRelease):
        pub.publish(
            seeded.worker,
            tenant_id="t-north",
            brand_id="br-north",
            snapshots=old.snapshots,
            expected={"north-1": 1, "north-2": 1},
            now=__import__("datetime").datetime.now(__import__("datetime").UTC),
        )
    assert seeded.pointer()[:2] == (2, winner.snapshots["north-1"])
    rej = seeded.sql(
        "SELECT details FROM audit_log WHERE action = 'pipeline.run_rejected' ORDER BY audit_id"
    )
    assert rej[-1][0]["code"] == "STALE_RELEASE"


def test_an_older_source_cut_is_stale_even_with_the_current_generation(seeded):
    seeded.release()  # source cut LATER, generation 2
    older = seeded.release(as_of=MON, publish=False)  # cut Monday 12:00 < Tuesday... < LATER
    with pytest.raises(pub.StaleRelease):
        pub.publish(
            seeded.worker,
            tenant_id="t-north",
            brand_id="br-north",
            snapshots=older.snapshots,
            expected={"north-1": 2, "north-2": 2},
            now=__import__("datetime").datetime.now(__import__("datetime").UTC),
        )
    assert seeded.pointer()[0] == 2


def test_concurrent_publishes_have_exactly_one_winner(seeded):
    a, b = seeded.release(publish=False), seeded.release(publish=False)
    gate = Barrier(2)
    now = __import__("datetime").datetime.now(__import__("datetime").UTC)

    def go(r):
        gate.wait()
        try:
            return pub.publish(
                seeded.worker,
                tenant_id="t-north",
                brand_id="br-north",
                snapshots=r.snapshots,
                expected={"north-1": 1, "north-2": 1},
                now=now,
            )
        except pub.StaleRelease:
            return "stale"

    with ThreadPoolExecutor(2) as ex:
        out = list(ex.map(go, [a, b]))
    assert sorted(map(str, out)) == sorted(
        [str({"north-1": "published", "north-2": "published"}), "stale"]
    )
    gen, sid, *_ = seeded.pointer()
    assert gen == 2 and sid in (a.snapshots["north-1"], b.snapshots["north-1"])


def test_an_injected_engine_mismatch_blocks_publication_and_keeps_the_pointer(seeded):
    before = seeded.pointer()
    n_snap = seeded.sql("SELECT count(*) FROM snapshots")[0][0]
    with pytest.raises(ParityFailed) as e:
        seeded.release(fault="drop_tombstone")  # DuckDB keeps the tombstoned e-1120-a
    assert e.value.report["status"] == "fail"
    assert [m["provider_id"] for m in e.value.report["mismatches"]] == [1120]
    assert seeded.pointer() == before
    assert seeded.sql("SELECT count(*) FROM snapshots")[0][0] == n_snap  # nothing staged
    a = seeded.sql(
        "SELECT details FROM audit_log WHERE action = 'pipeline.run_rejected' ORDER BY audit_id"
    )
    assert a[-1][0]["code"] == "PARITY"


def test_a_failed_validation_marks_the_stage_failed_and_keeps_the_pointer(seeded):
    before = seeded.pointer()
    r = seeded.release(publish=False)
    prefix = f"tenant=t-north/run={r.run_id}/"
    m = Manifest.model_validate_json(seeded.store.get(prefix + "manifest.json"))
    with pytest.raises(pub.ValidationFailed):
        pub.validate_staged(seeded.worker, m, r.snapshots, {"north-1": {1, 2}, "north-2": set()})
    st = seeded.sql(
        "SELECT status FROM snapshots WHERE snapshot_id = CAST(:s AS uuid)",
        s=r.snapshots["north-1"],
    )
    assert st[0][0] == "failed"
    with pytest.raises(pub.StaleRelease):  # a failed snapshot can never be published
        pub.publish(
            seeded.worker,
            tenant_id="t-north",
            brand_id="br-north",
            snapshots=r.snapshots,
            expected={"north-1": 1, "north-2": 1},
            now=__import__("datetime").datetime.now(__import__("datetime").UTC),
        )
    assert seeded.pointer() == before


def test_rerunning_the_same_manifest_reuses_the_staged_snapshot(seeded):
    first = seeded.release(publish=False)
    again = seeded.release(publish=False, run_id=first.run_id)  # resume after the manifest exists
    assert again.snapshots == first.snapshots and again.manifest_digest == first.manifest_digest
