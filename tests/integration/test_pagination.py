import hashlib
import json

import pytest
from sqlalchemy import text
from tl_api.facts import parse, publish_snapshot
from tl_api.tokens import TokenKeys
from tl_platform.db import tenant_tx

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-04")]

LIST = "/v1/territories/north-1/recommendations"
MON = "2026-01-05T12:00:00Z"


def add_providers(api, first: int, n: int) -> None:
    """n extra eventless providers (score 50) in north-1, then publish the next generation."""
    with tenant_tx(api.admin, "t-north") as c:
        for pid in range(first, first + n):
            c.execute(
                text(
                    "INSERT INTO providers (tenant_id, provider_id, display_name, specialty) "
                    "VALUES ('t-north', :p, 'x', :s)"
                ),
                {"p": pid, "s": "cardiology" if pid % 2 == 0 else "oncology"},
            )
            c.execute(
                text("INSERT INTO provider_territories VALUES ('t-north', :p, 'north-1')"),
                {"p": pid},
            )
            c.execute(
                text(
                    "INSERT INTO plan_assignments (tenant_id, brand_id, provider_id, "
                    "territory_id, valid_from, plan_id, target_contacts) VALUES "
                    "('t-north', 'br-north', :p, 'north-1', '2025-10-01Z', 'PLAN-7', 4)"
                ),
                {"p": pid},
            )
        publish_snapshot(c, "t-north", "br-north", "north-1", parse(MON))


@pytest.fixture
def big(api):
    add_providers(api, 3001, 60)  # 7 golden ranked + 60 = 67 ranked rows, generation 2
    return api


def ids(body):
    return [i["provider_id"] for i in body["items"]]


def test_first_page_is_50_rows_with_ties_in_provider_order_and_pages_cover_everything(big):
    p1 = big.get("rep-north", LIST).json()
    assert len(p1["items"]) == 50 and p1["limit"] == 50 and p1["next_cursor"]
    assert [i["rank"] for i in p1["items"]] == list(range(1, 51))
    assert ids(p1)[:6] == [1008, 1015, 1042, 1077, 1090, 1120]  # 1042 before its tie 1077
    p2 = big.get("rep-north", LIST, params={"cursor": p1["next_cursor"]}).json()
    assert p2["snapshot"]["id"] == p1["snapshot"]["id"]
    assert len(p2["items"]) == 17 and p2["next_cursor"] is None
    assert ids(p2)[-1] == 1099 and p2["items"][0]["rank"] == 51
    assert sorted(ids(p1) + ids(p2)) == sorted(
        [1008, 1015, 1042, 1077, 1090, 1120, 1099, *range(3001, 3061)]
    )


def test_limit_bounds_are_enforced(big):
    for bad in (0, 51):
        r = big.get("rep-north", LIST, params={"limit": bad})
        assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    assert len(big.get("rep-north", LIST, params={"limit": 5}).json()["items"]) == 5


def test_filter_matches_normalised_values_and_a_changed_filter_invalidates_the_cursor(big):
    p1 = big.get("rep-north", LIST, params={"specialty": "cardiology", "limit": 10}).json()
    assert ids(p1)[:3] == [1008, 1042, 1090] and p1["next_cursor"]
    assert all(i["specialty"] == "cardiology" for i in p1["items"])
    same = big.get(
        "rep-north",
        LIST,
        params={
            "specialty": [" CARDIOLOGY", "cardiology"],
            "limit": 10,
            "cursor": p1["next_cursor"],
        },
    )
    assert same.status_code == 200 and ids(same.json())[0] == 3014
    for params in ({"specialty": "oncology"}, {}):
        r = big.get("rep-north", LIST, params={**params, "limit": 10, "cursor": p1["next_cursor"]})
        assert (r.status_code, r.json()["error"]["code"]) == (400, "cursor_invalid")


def test_tampered_cursors_are_rejected_without_a_reason(big):
    c = big.get("rep-north", LIST).json()["next_cursor"]
    body, sig = c.split(".")
    flipped_sig = f"{body}.{sig[:-2]}{'A' if sig[-2] != 'A' else 'B'}{sig[-1]}"
    flipped_body = f"{body[:-2]}{'A' if body[-2] != 'A' else 'B'}{body[-1]}.{sig}"
    for bad in (flipped_sig, flipped_body, "garbage", "a.b"):
        r = big.get("rep-north", LIST, params={"cursor": bad})
        assert (r.status_code, r.json()["error"]) == (
            400,
            {
                "code": "cursor_invalid",
                "message": "Cursor is not valid.",
                "trace_id": r.json()["error"]["trace_id"],
                "details": {},
            },
        )


def test_cursor_bound_to_tenant_territory_and_principal(big):
    c = big.get("op-north", LIST).json()["next_cursor"]
    other_terr = big.get(
        "op-north", "/v1/territories/north-2/recommendations", params={"cursor": c}
    )
    other_user = big.get("rep-north", LIST, params={"cursor": c})
    other_tenant = big.get(
        "rep-south", "/v1/territories/south-1/recommendations", params={"cursor": c}
    )
    for r in (other_terr, other_user, other_tenant):
        assert (r.status_code, r.json()["error"]["code"]) == (400, "cursor_invalid")
    assert big.get("op-north", LIST, params={"cursor": c}).status_code == 200


def test_expired_cursor_gives_410_with_a_restart_href_keeping_filters(big):
    big.post(None, "/_demo/clock", json={"now": "2026-01-06T00:00:00Z"})
    c = big.get("rep-north", LIST, params={"specialty": "oncology", "limit": 5}).json()[
        "next_cursor"
    ]
    big.post(None, "/_demo/clock", json={"now": "2026-01-06T00:14:00Z"})
    assert (
        big.get(
            "rep-north", LIST, params={"specialty": "oncology", "limit": 5, "cursor": c}
        ).status_code
        == 200
    )
    big.post(None, "/_demo/clock", json={"now": "2026-01-06T00:16:00Z"})
    r = big.get("rep-north", LIST, params={"specialty": "oncology", "limit": 5, "cursor": c})
    assert (r.status_code, r.json()["error"]["code"]) == (410, "cursor_expired")
    href = r.json()["error"]["details"]["restart"]["href"]
    assert href == f"{LIST}?specialty=oncology"
    assert big.get("rep-north", href).status_code == 200


def test_cursor_for_a_vanished_snapshot_gives_410_snapshot_removed(big):
    me = big.get("rep-north", "/v1/me").json()["principal"]["id"]
    fh = hashlib.sha256(json.dumps({"specialty": []}, separators=(",", ":")).encode()).hexdigest()
    forged = TokenKeys("k1:test-secret").sign(
        {
            "v": 1,
            "iat": 0,
            "exp": 4102444800,
            "t": "t-north",
            "r": "north-1",
            "p": me,
            "s": "00000000-0000-0000-0000-0000000000ff",
            "sort": "score_desc_provider_asc",
            "f": fh,
            "l": [73, 1042],
        }
    )
    r = big.get("rep-north", LIST, params={"cursor": forged})
    assert (r.status_code, r.json()["error"]["code"]) == (410, "snapshot_removed")
    assert r.json()["error"]["details"]["restart"]["href"] == LIST


def test_paging_stays_on_its_snapshot_when_a_new_one_is_published(big):
    p1 = big.get("rep-north", LIST).json()
    assert p1["snapshot"]["generation"] == 2
    add_providers(big, 3061, 3)  # generation 3, now 70 ranked rows
    p2 = big.get("rep-north", LIST, params={"cursor": p1["next_cursor"]}).json()
    assert p2["snapshot"]["id"] == p1["snapshot"]["id"] and p2["snapshot"]["generation"] == 2
    assert len(p2["items"]) == 17 and 3061 not in ids(p2)
    fresh = big.get("rep-north", LIST).json()
    assert fresh["snapshot"]["generation"] == 3
    fresh2 = big.get("rep-north", LIST, params={"cursor": fresh["next_cursor"]}).json()
    assert len(fresh2["items"]) == 20 and 3063 in ids(fresh2)
