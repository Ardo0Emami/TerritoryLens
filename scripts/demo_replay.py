"""Replays the golden timeline through the demo clock; run in the toolbox."""

import json
import os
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
