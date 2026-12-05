# ruff: noqa: E501
"""AC-08 (doc 06 section 10): lock-order lint. The commit takes locks in the documented order
(idempotency advisory lock, policy_pointer, provider_state, preview), and no other writer takes
more than one of the three shared rows, so no lock cycle can form."""

from pathlib import Path

import pytest

pytestmark = pytest.mark.ac("AC-08")
ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "services" / "api" / "src" / "tl_api" / "decisions.py"


def test_commit_acquires_locks_in_the_documented_order():
    src = SRC.read_text(encoding="utf-8")
    start = src.index("def create_decision")
    body = src[start : src.index("\ndef ", start + 1)]
    marks = [
        "pg_advisory_xact_lock",
        "FROM policy_pointer",
        "FROM provider_state",
        "FROM previews",
    ]
    pos = [body.index(m) for m in marks]
    assert pos == sorted(pos)
    assert body.count("FOR SHARE") == 2 and body.count("FOR UPDATE") == 1


PUBLISH = SRC.with_name("policies.py")  # draft row, then policy_pointer


def test_publish_locks_only_its_draft_then_policy_pointer():
    src = PUBLISH.read_text(encoding="utf-8")
    assert "provider_state" not in src and "pg_advisory" not in src and "FOR SHARE" not in src
    assert src.rindex("body.draft_id, lock=True)") < src.rindex(
        "_current(conn, tenant, brand, lock=True)"
    )


def test_no_module_other_than_the_commit_and_publish_locks_policy_pointer():
    for p in (ROOT / "services").rglob("src/**/*.py"):
        text = p.read_text(encoding="utf-8")
        if p in (SRC, PUBLISH):
            continue
        for at in (i for i in range(len(text)) if text.startswith("policy_pointer", i)):
            assert (
                "FOR UPDATE" not in text[at : at + 300] and "FOR SHARE" not in text[at : at + 300]
            ), p
