"""Loads tests/fixtures/golden.yaml into the database (demo/test only; runs as the owner role
because the app roles cannot write events, state or snapshot rows)."""

import json
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import Connection, Engine, text
from tl_pipelines.run import run_pipeline
from tl_platform.adapters.objectstore import FsObjectStore
from tl_platform.adapters.warehouse import PostgresWarehouse
from tl_platform.digest import event_digest
from tl_platform.facts import iso, parse
from tl_platform.ports import ObjectStorePort

# shortcut: path is relative to the repo checkout (editable workspace install), not packaged
GOLDEN = Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "golden.yaml"

# demo key -> (tenant, role, assigned territories). Keys resolve to principals(issuer 'demo').
DEMO_PRINCIPALS: dict[str, tuple[str, str, list[str]]] = {
    "rep-north": ("t-north", "rep", ["north-1"]),
    "op-north": ("t-north", "operator", ["north-1", "north-2"]),
    "rep-south": ("t-south", "rep", ["south-1"]),
    "op-south": ("t-south", "operator", ["south-1", "south-2"]),
    "rep-unassigned": ("t-north", "rep", []),
    "no-membership": ("t-north", "", []),
}


def _ins(conn: Connection, sql: str, **p: Any) -> None:
    conn.execute(text(sql), p)


def seed(admin: Engine, *, reset: bool = False, store: ObjectStorePort | None = None) -> bool:
    """Seed the golden scenario. Returns False if already seeded (and not `reset`). The Monday
    snapshot is built through the analytics pipeline (events -> warehouse -> export -> engines ->
    publish), not written directly."""
    doc = yaml.safe_load(GOLDEN.read_text(encoding="utf-8"))
    as_of = parse(doc["snapshot"]["as_of"])
    assert as_of is not None
    syncs = [s for s in map(parse, doc["feed_syncs"]) if s and s <= as_of]
    with admin.begin() as c:
        if reset:
            c.execute(text("TRUNCATE tenants, principals CASCADE"))
            c.execute(text("TRUNCATE warehouse.events"))
        elif c.execute(text("SELECT 1 FROM principals LIMIT 1")).first():  # principals: no RLS
            return False
        for tenant, t in doc["tenants"].items():
            _seed_tenant(c, doc, tenant, t, as_of, max(syncs))
    store = store or FsObjectStore(os.environ.get("OBJECT_STORE_ROOT", "/tmp/tl-object-store"))
    warehouse = PostgresWarehouse("", engine=admin)  # the seed role may read and write it
    for tenant, t in doc["tenants"].items():
        warehouse.upsert_events(
            [
                {
                    "tenant_id": tenant,
                    "event_id": e["id"],
                    "revision": e.get("rev", 1),
                    "payload": {
                        "provider_id": e["provider"],
                        "event_type": e["kind"],
                        "occurred_at": e["occurred_at"],
                        "known_at": e.get("known_at") or iso(_known(e)),
                        "is_tombstone": e.get("tombstone", False),
                        "plan_ref": e.get("plan_ref"),
                    },
                }
                for e in t["events"]
            ]
        )
        run_pipeline(
            engine=admin,
            warehouse=warehouse,
            store=store,
            tenant_id=tenant,
            brand_id=t["brand"],
            as_of=as_of,
            known_through=as_of,
            now=as_of,
            publish=True,
        )
    return True


def _known(e: dict[str, Any]) -> datetime:
    occ = parse(e["occurred_at"])
    assert occ is not None
    return occ + timedelta(minutes=5)


def sync_feeds(admin: Engine, at: datetime) -> None:
    """Demo connector stand-in: validated feed sync at `at` for every tenant (C2 replaces it)."""
    doc = yaml.safe_load(GOLDEN.read_text(encoding="utf-8"))
    with admin.begin() as c:
        for tenant in doc["tenants"]:
            c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})
            c.execute(
                text(
                    "UPDATE feed_checkpoints SET last_validated_sync_at = :a "
                    "WHERE feed_id = 'crm_events'"
                ),
                {"a": at},
            )


def _seed_tenant(
    c: Connection, doc: dict[str, Any], tenant: str, t: dict[str, Any], as_of: Any, sync: Any
) -> None:
    c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})
    brand, plan = t["brand"], t["plan"]
    _ins(c, "INSERT INTO tenants (id, name) VALUES (:t, :t)", t=tenant)
    _ins(c, "INSERT INTO brands (tenant_id, brand_id, name) VALUES (:t, :b, :b)", t=tenant, b=brand)
    for terr, providers in t["territories"].items():
        _ins(c, "INSERT INTO territories VALUES (:t, :r, :b, :r)", t=tenant, r=terr, b=brand)
        for pid in providers:
            c.execute(
                text(
                    "INSERT INTO providers (tenant_id, provider_id, display_name, specialty) "
                    "VALUES (:t, :p, :n, :s) ON CONFLICT DO NOTHING"
                ),
                {
                    "t": tenant,
                    "p": pid,
                    "n": f"Dr. Synthetic {pid}",
                    "s": "cardiology" if pid % 2 == 0 else "oncology",
                },
            )
            _ins(
                c,
                "INSERT INTO provider_territories (tenant_id, provider_id, territory_id) "
                "VALUES (:t, :p, :r)",
                t=tenant,
                p=pid,
                r=terr,
            )
            if pid not in t["no_plan"]:
                _ins(
                    c,
                    "INSERT INTO plan_assignments (tenant_id, brand_id, provider_id, "
                    "territory_id, valid_from, plan_id, target_contacts) "
                    "VALUES (:t, :b, :p, :r, :v, :pl, :tc)",
                    t=tenant,
                    b=brand,
                    p=pid,
                    r=terr,
                    v=plan["valid_from"],
                    pl=plan["plan_id"],
                    tc=plan["target_contacts"],
                )
    rules = doc["policies"]["v4"]
    _ins(
        c,
        "INSERT INTO policy_versions (tenant_id, brand_id, policy_version, rules, checksum, "
        "published_at) VALUES (:t, :b, 'v4', CAST(:r AS jsonb), :c, :a)",
        t=tenant,
        b=brand,
        r=json.dumps(rules["rules"]),
        c=rules["checksum"],
        a=as_of,
    )
    _ins(c, "INSERT INTO policy_pointer VALUES (:t, :b, 'v4', 1)", t=tenant, b=brand)
    fcp = str(uuid.uuid4())
    _ins(
        c,
        "INSERT INTO feed_checkpoints (tenant_id, brand_id, feed_id, feed_checkpoint_id, "
        "source_watermark, last_validated_sync_at, completeness) "
        "VALUES (:t, :b, 'crm_events', :f, :a, :s, 'complete')",
        t=tenant,
        b=brand,
        f=fcp,
        a=as_of,
        s=sync,
    )
    touch: dict[int, Any] = {}
    for e in t["events"]:
        occ = parse(e["occurred_at"])
        assert occ is not None
        known = parse(e.get("known_at")) or occ + timedelta(minutes=5)
        vendor_payload = {"plan_ref": e["plan_ref"]} if "plan_ref" in e else {}
        payload = json.dumps(vendor_payload, sort_keys=True)
        _ins(
            c,
            "INSERT INTO event_revisions (tenant_id, source_event_id, source_revision, "
            "provider_id, source_event_kind, source_schema_version, occurred_at, is_tombstone, "
            "known_at, payload, payload_digest) VALUES (:t, :e, :v, :p, :k, 1, :o, :d, :ka, "
            "CAST(:pl AS jsonb), :dg)",
            t=tenant,
            e=e["id"],
            v=e.get("rev", 1),
            p=e["provider"],
            k=e["kind"],
            o=occ,
            d=e.get("tombstone", False),
            ka=known,
            pl=payload,
            dg=event_digest(
                {  # exactly what the CRM vendor sends for this event (crm_mock.load_golden)
                    "provider_id": e["provider"],
                    "kind": e["kind"],
                    "schema_version": 1,
                    "occurred_at": e["occurred_at"],
                    "known_at": e.get("known_at") or iso(known),
                    "tombstone": e.get("tombstone", False),
                    "payload": vendor_payload,
                }
            ),
        )
        if e["kind"] == "digital_touch":
            touch[e["provider"]] = (e["id"], occ, known)
    for pid in {p for ps in t["territories"].values() for p in ps}:
        restr = [
            {"id": r["id"], "starts_at": r["starts_at"], "ends_at": r["ends_at"]}
            for r in t["restrictions"]
            if r["provider"] == pid
        ]
        tid, tocc, tknown = touch.get(pid, (None, None, None))
        refs = (
            [
                {
                    "id": tid,
                    "kind": "digital_touch",
                    "occurred_at": iso(tocc),
                    "known_at": iso(tknown),
                }
            ]
            if tid
            else []
        )
        _ins(
            c,
            "INSERT INTO provider_state (tenant_id, brand_id, provider_id, state_version, "
            "restrictions, latest_touch_event_id, latest_touch_revision, "
            "latest_touch_occurred_at, evidence_refs, updated_at, feed_checkpoint_id) VALUES "
            "(:t, :b, :p, 1, CAST(:r AS jsonb), :te, :tr, :to, CAST(:er AS jsonb), :a, "
            "CAST(:f AS uuid))",
            t=tenant,
            b=brand,
            p=pid,
            r=json.dumps(restr),
            te=tid,
            tr=1 if tid else None,
            to=tocc,
            er=json.dumps(refs),
            a=as_of,
            f=fcp,
        )
    for key, (ptenant, role, terrs) in DEMO_PRINCIPALS.items():
        if ptenant != tenant:
            continue
        pid_ = uuid.uuid5(uuid.NAMESPACE_URL, f"tl-demo-principal/{key}")
        _ins(
            c,
            "INSERT INTO principals (principal_id, issuer, subject, kind, home_tenant_id) "
            "VALUES (:p, 'demo', :s, 'user', :t)",
            p=pid_,
            s=key,
            t=tenant,
        )
        if role:
            _ins(
                c,
                "INSERT INTO memberships (tenant_id, membership_id, principal_id, role, "
                "brand_id) VALUES (:t, :m, :p, :r, :b)",
                t=tenant,
                m=pid_,
                p=pid_,
                r=role,
                b=brand,
            )
            for terr in terrs:
                _ins(
                    c,
                    "INSERT INTO territory_assignments (tenant_id, membership_id, territory_id) "
                    "VALUES (:t, :m, :r)",
                    t=tenant,
                    m=pid_,
                    r=terr,
                )
