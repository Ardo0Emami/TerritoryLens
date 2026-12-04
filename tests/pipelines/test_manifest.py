# ruff: noqa: E501
"""AC-12: the manifest validator rejects each failure class and never replaces accepted objects."""

import io
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from tl_pipelines.common import sha256
from tl_pipelines.manifest import ManifestRejected, digest, manifest_bytes, seal

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-12")]


def disk(store, key: str) -> Path:
    return Path(store._root) / key


def reseal(r, **changes) -> None:
    """Rewrite manifest.json with valid digest after changing fields (an attacker's best case)."""
    body = r.manifest.model_dump(mode="json")
    for k, v in changes.items():
        body[k] = v(body[k]) if callable(v) else v
    disk(r.store, r.key).write_bytes(manifest_bytes(seal(body)))


def code(r) -> ManifestRejected:
    with pytest.raises(ManifestRejected) as e:
        r.validate()
    return e.value


def test_valid_run_is_accepted_with_declared_counts(run_export):
    r = run_export()
    v = r.validate()
    assert (v.events.num_rows, v.population.num_rows) == (9, 3)
    assert r.manifest.expected.tombstone_rows == 1
    assert r.manifest.source_watermarks.events_max_known_at == "2026-01-05T09:00:00Z"


def test_tampered_counts_are_rejected(run_export):
    r = run_export()
    reseal(r, expected=lambda e: {**e, "event_rows": 10})
    assert code(r).code == "TAMPERED"


def test_tampered_object_bytes_are_rejected(run_export):
    r = run_export()
    p = disk(r.store, r.manifest.objects[0].key)
    p.write_bytes(p.read_bytes() + b"x")
    e = code(r)
    assert (e.code, e.keys) == ("TAMPERED", [r.manifest.objects[0].key])


def test_wrong_declared_row_count_is_rejected(run_export):
    r = run_export()
    reseal(r, objects=lambda o: [{**o[0], "rows": 8}])
    assert code(r).code == "TAMPERED"


def test_unknown_field_is_malformed(run_export):
    r = run_export()
    body = json.loads(disk(r.store, r.key).read_text())
    body["surprise"] = 1
    disk(r.store, r.key).write_text(json.dumps(body))
    assert code(r).code == "MALFORMED"


def test_digest_mismatch_is_malformed(run_export):
    r = run_export()
    body = json.loads(disk(r.store, r.key).read_text())
    body["created_at"] = "2030-01-01T00:00:00Z"
    disk(r.store, r.key).write_text(json.dumps(body))
    assert code(r).code == "MALFORMED"


def test_non_utc_timestamp_is_malformed(run_export):
    r = run_export()
    body = r.manifest.model_dump(mode="json")
    body["as_of"] = "2026-01-05T12:00:00+02:00"
    disk(r.store, r.key).write_bytes(json.dumps(body).encode())
    assert code(r).code == "MALFORMED"


def test_parquet_schema_difference_is_malformed(run_export):
    r = run_export()
    wrong = io.BytesIO()
    pq.write_table(pa.table({"nope": [1]}), wrong)
    data = wrong.getvalue()
    key = r.manifest.objects[0].key
    disk(r.store, key).write_bytes(data)
    reseal(r, objects=lambda o: [{**o[0], "sha256": sha256(data), "bytes": len(data), "rows": 1}])
    assert code(r).code == "MALFORMED"


def test_missing_declared_object_is_rejected(run_export):
    r = run_export()
    disk(r.store, r.manifest.objects[0].key).unlink()
    e = code(r)
    assert (e.code, e.keys) == ("MISSING", [r.manifest.objects[0].key])


def test_missing_manifest_is_missing(run_export):
    r = run_export()
    disk(r.store, r.key).unlink()
    assert code(r).code == "MISSING"


def test_key_outside_the_run_prefix_is_rejected(run_export):
    r = run_export()
    other = "tenant=t-south/run=run-1/events/part-0000.parquet"
    reseal(r, objects=lambda o: [{**o[0], "key": other}])
    e = code(r)
    assert (e.code, e.keys) == ("DISALLOWED_PREFIX", [other])


def test_path_traversal_is_rejected(run_export):
    r = run_export()
    key = "tenant=t-north/run=run-1/../run-2/events/part-0000.parquet"
    reseal(r, objects=lambda o: [{**o[0], "key": key}])
    assert code(r).code == "DISALLOWED_PREFIX"


def test_undeclared_parquet_under_the_prefix_is_unexpected(run_export):
    r = run_export()
    extra = "tenant=t-north/run=run-1/events/part-0001.parquet"
    disk(r.store, extra).write_bytes(disk(r.store, r.manifest.objects[0].key).read_bytes())
    e = code(r)
    assert (e.code, e.keys) == ("UNEXPECTED", [extra])


def test_foreign_tenant_rows_are_cross_scope(run_export, rows):
    rows = rows("t-north") + rows("t-south")[:1]
    r = run_export(rows=rows, filtered=False)
    assert code(r).code == "CROSS_SCOPE"


def test_manifest_of_another_tenant_than_requested_is_cross_scope(run_export):
    from tl_pipelines.manifest import validate

    r = run_export()
    with pytest.raises(ManifestRejected) as e:
        validate(r.store, r.key, tenant_id="t-south", as_of=r.as_of)
    assert e.value.code == "CROSS_SCOPE"


def test_rows_known_after_the_cut_are_a_cut_violation(run_export, rows):
    r = run_export(rows=rows("t-north"), filtered=False)
    assert code(r).code == "CUT_VIOLATION"


def test_conflicting_duplicate_revision_is_invalid_record(run_export, rows):
    rows = rows("t-north")
    rows.append({**rows[0], "event_type": "inbound_response"})  # E1 rev 1, different payload
    assert code(run_export(rows=rows)).code == "INVALID_RECORD"


def test_identical_duplicate_revision_is_accepted(run_export, rows):
    rows = rows("t-north")
    assert run_export(rows=rows + [rows[0]]).validate().events.num_rows == 10


def test_resume_returns_the_accepted_manifest_and_replaces_nothing(run_export, store):
    first = run_export()
    before = {k: disk(store, k).read_bytes() for k in store.list("")}
    again = run_export()  # same run_id: resume after the manifest exists
    assert again.manifest == first.manifest
    assert {k: disk(store, k).read_bytes() for k in store.list("")} == before


def test_resume_with_a_corrupted_object_fails_tampered_and_keeps_the_object(run_export, store):
    first = run_export()
    disk(store, first.key).unlink()  # crash before the manifest: objects exist, manifest does not
    pop_key = first.manifest.population.key
    disk(store, pop_key).write_bytes(b"corrupt")
    with pytest.raises(ManifestRejected) as e:
        run_export()
    assert e.value.code == "TAMPERED"
    assert disk(store, pop_key).read_bytes() == b"corrupt"  # never overwritten


def test_digest_is_over_canonical_json_without_the_digest_field(run_export):
    m = run_export().manifest
    assert m.manifest_digest == digest(m.model_dump(mode="json"))
