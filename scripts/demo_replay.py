"""Replays the golden timeline through the demo clock; run in the toolbox."""

import json
import os
import time
import urllib.request

BASE = os.environ.get("DEMO_URL", "http://web")
CUTS = [
    ("Mon snapshot", "2026-01-05T12:00:00Z"),
    ("Tue 10:05", "2026-01-06T10:05:00Z"),
    ("Tue 10:15", "2026-01-06T10:15:00Z"),
    ("Thu 10:00", "2026-01-08T10:00:00Z"),
    ("Thu 11:00", "2026-01-08T11:00:00Z"),
]


def call(path, body=None, principal=None):
    h = {"content-type": "application/json"}
    if principal:
        h["X-Demo-Principal"] = principal
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(BASE + path, data, h)) as r:
        return json.load(r)


call("/_demo/reset", {})
for label, at in CUTS:
    call("/_demo/clock", {"now": at, "sync": True})  # sync simulates the connector (lands in C2)
    ref = call("/v1/me", principal="rep-north")["territories"][0]["snapshot"]["ref"]
    b = call(
        "/v1/providers/1042/decision-preview",
        {"territory_id": "north-1", "snapshot_ref": ref},
        "rep-north",
    )
    until = b.get("reevaluate_at")
    print(
        f"{label:13} {at}  provider 1042 (policy v4): {b['status']} {b['reasons']}"
        + (f" until {until}" if until else "")
    )


def preview_1042(label, at):
    ref = call("/v1/me", principal="rep-north")["territories"][0]["snapshot"]["ref"]
    b = call(
        "/v1/providers/1042/decision-preview",
        {"territory_id": "north-1", "snapshot_ref": ref},
        "rep-north",
    )
    until = b.get("reevaluate_at")
    print(
        f"{label:13} {at}  provider 1042 (policy {b['versions']['policy_version']}): "
        f"{b['status']} {b['reasons']}" + (f" until {until}" if until else "")
    )


# Thursday 11:00: the operator compares v4 (48 h) with a 72 h draft, then publishes it.
print("\nOperator (op-north) simulates a 72 h cooldown at Thu 11:00")
op = "op-north"
pol = call("/v1/policies", principal=op)
pid = pol["policy_id"]
draft = call(f"/v1/policies/{pid}/drafts", {"cooldown_hours": 72}, op)
sim = call(
    f"/v1/policies/{pid}/simulation",
    {"draft_id": draft["draft_id"], "draft_version": draft["draft_version"]},
    op,
)
while True:
    view = call(f"/v1/simulations/{sim['result_id']}", principal=op)
    if view["state"] in ("complete", "failed"):
        break
    time.sleep(1)
assert view["state"] == "complete", view
r = view["result"]
n = r["denominator"]
for status, was in r["baseline"]["counts"].items():
    now = r["candidate"]["counts"][status]
    print(f"  {status:18} v4 {was:2}  draft {now:2}  change {now - was:+d}   (of {n} providers)")
o = r["overlap"]
print(
    f"  top-20 overlap {o['intersection']} of {o['union']}, jaccard {o['jaccard_bp'] / 10000:.4f}"
)
for c in r["changed_providers"]:
    print(
        f"  provider {c['provider_id']}: {c['from_status']} -> {c['to_status']} "
        f"({c['reason']}) until {c['reevaluate_at']}"
    )
pub = call(
    f"/v1/policies/{pid}/publish",
    {
        "draft_id": draft["draft_id"],
        "candidate_draft_version": draft["draft_version"],
        "checksum": draft["checksum"],
        "expected_prior_version": pol["published"]["policy_version"],
        "reason": "Longer cooldown after digital touches",
    },
    op,
)
print(
    f"Published {pub['policy_version']} (was {pub['previous_version']}); Monday snapshot keeps v4"
)
preview_1042("Thu 11:00", "2026-01-08T11:00:00Z")
call("/_demo/clock", {"now": "2026-01-09T10:00:00Z", "sync": True})
preview_1042("Fri 10:00", "2026-01-09T10:00:00Z")
