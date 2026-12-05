"""Scorer Lambda: byte parity with the in-process adapter, N/N-1 request compatibility, artifact."""

import importlib.util
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from tl_platform.adapters.scoring import InProcessScoringAdapter
from tl_platform.ports import ScorerUnavailable
from tl_scoring_lambda.handler import UnsupportedVersion, handle, lambda_handler

ROOT = Path(__file__).resolve().parents[3]

# Scoring reads snapshot features only; the cut (Tue 10:05/10:15, Thu) and policy (v4/v5) change
# readiness, never the score. So every golden cut of provider 1042 sends the Monday vector
# 8000/5000/10000 (doc 00: 5000*8000 + 3500*5000 + 1500*10000 = 72_500_000 micro -> 73).
P1042 = {"interest_bp": 8000, "follow_up_due_bp": 5000, "coverage_gap_bp": 10000}
CASES = [
    (f"1042 {cut} {pol}", P1042)
    for cut in ("mon-snapshot", "tue-10:05", "tue-10:15", "thu-11:00")
    for pol in ("v4", "v5")
] + [
    ("floor", {"interest_bp": 0, "follow_up_due_bp": 0, "coverage_gap_bp": 0}),
    ("ceiling", {"interest_bp": 10000, "follow_up_due_bp": 10000, "coverage_gap_bp": 10000}),
]


def req(features: dict[str, int], version: int = 1) -> dict:
    return {"schema_version": version, "features": features}


@pytest.mark.parametrize("features", [c[1] for c in CASES], ids=[c[0] for c in CASES])
def test_handler_is_byte_identical_to_in_process_adapter(features: dict[str, int]) -> None:
    a = json.dumps(InProcessScoringAdapter().score(req(features)), sort_keys=True)
    b = json.dumps(lambda_handler(req(features)), sort_keys=True)
    assert a.encode() == b.encode()


def test_golden_1042_scores_73() -> None:
    out = lambda_handler(req(P1042))
    assert (out["index"], out["raw_micro"]) == (73, 72_500_000)


def test_accepts_previous_and_current_schema_and_echoes_it() -> None:
    prev, cur = handle(req(P1042, 0)), handle(req(P1042, 1))
    assert (prev["schema_version"], cur["schema_version"]) == (0, 1)
    assert {k: v for k, v in prev.items() if k != "schema_version"} == {
        k: v for k, v in cur.items() if k != "schema_version"
    }


@pytest.mark.parametrize("v", [2, -1, True, "1", None])
def test_rejects_other_schema_versions_with_typed_error(v: object) -> None:
    with pytest.raises(UnsupportedVersion):
        handle({"schema_version": v, "features": P1042})
    with pytest.raises(ScorerUnavailable):  # the API-side mapping stays SCORER_UNAVAILABLE
        InProcessScoringAdapter().score({"schema_version": v, "features": P1042})


def test_out_of_range_feature_is_rejected() -> None:
    with pytest.raises(ValueError):
        handle(req({**P1042, "interest_bp": 10001}))


def _build(tmp_path: Path) -> Path:
    spec = importlib.util.spec_from_file_location("build_lambda", ROOT / "scripts/build_lambda.py")
    assert spec and spec.loader
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.build(tmp_path / "scorer.zip")


def test_artifact_has_only_handler_and_decision_and_runs_on_bare_python(tmp_path: Path) -> None:
    z = _build(tmp_path)
    names = zipfile.ZipFile(z).namelist()
    assert {n.split("/")[0] for n in names} == {"tl_scoring_lambda", "tl_decision"}
    assert "tl_scoring_lambda/handler.py" in names
    assert not [n for n in names if "test" in n or not n.endswith(".py")]
    # -I -S: no site-packages, so any non-stdlib import in the zip would fail here.
    code = (
        "import sys, json; sys.path.insert(0, sys.argv[1]);"
        "from tl_scoring_lambda.handler import lambda_handler as h;"
        "print(json.dumps(h({'schema_version': 1, 'features':"
        "{'interest_bp': 8000, 'follow_up_due_bp': 5000, 'coverage_gap_bp': 10000}})))"
    )
    r = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code, str(z)], capture_output=True, text=True, check=True
    )
    assert json.loads(r.stdout)["index"] == 73
