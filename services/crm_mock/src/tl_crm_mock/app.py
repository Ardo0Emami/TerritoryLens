"""Synthetic CRM, doc 07 sections 1-2. State is in-process: run exactly one worker process."""

import asyncio
import base64
import fnmatch
import hashlib
import hmac
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response

FIXTURE = Path(
    os.environ.get("CRM_MOCK_FIXTURE_PATH")
    or Path(__file__).parents[4] / "tests" / "fixtures" / "golden.yaml"
)
ACTIONS = {
    "status",
    "expire_auth",
    "delay",
    "repeat_events",
    "reorder_events",
    "timeout_after_commit",
}


def _z(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def load_golden() -> dict[str, list[dict[str, Any]]]:
    # shortcut: pyyaml is a dev-group dependency only (toolbox venv); add it to this package when
    # the mock ships in a slim image.
    import yaml

    out: dict[str, list[dict[str, Any]]] = {}
    for tenant, spec in yaml.safe_load(FIXTURE.read_text("utf-8"))["tenants"].items():
        evs = [
            {
                "event_id": e["id"],
                "revision": e.get("rev", 1),
                "provider_id": e["provider"],
                "kind": e["kind"],
                "schema_version": 1,
                "occurred_at": e["occurred_at"],
                "known_at": e.get("known_at") or _z(_t(e["occurred_at"]) + timedelta(minutes=5)),
                "tombstone": e.get("tombstone", False),
                "payload": {"plan_ref": e["plan_ref"]} if "plan_ref" in e else {},
            }
            for e in spec["events"]
        ]
        evs.sort(key=lambda e: (e["known_at"], e["event_id"], e["revision"]))
        for i, e in enumerate(evs, 1):
            e["known_seq"] = i
        out[tenant] = evs
    return out


class _State:
    def __init__(self) -> None:
        self.offset = timedelta(0)
        self.tokens: dict[str, tuple[str, datetime]] = {}
        self.reset()

    def reset(self) -> None:
        self.events = load_golden()
        self.notes: dict[str, dict[str, dict[str, Any]]] = {}
        self.calls: dict[str, int] = {}
        self.script: dict[str, Any] | None = None
        self.hits: dict[int, int] = {}
        self.seq = 0

    def now(self) -> datetime:
        return datetime.now(UTC) + self.offset


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _truthy(v: str | None) -> bool:
    return (v or "").lower() in ("1", "true", "yes")


def create_app(
    *,
    app_env: str | None = None,
    controls: bool | None = None,
    control_token: str | None = None,
    client_secret: str | None = None,
    note_mode: str | None = None,
    token_ttl: int = 300,
) -> FastAPI:
    env = os.environ.get
    app_env = app_env or env("APP_ENV", "production")
    controls = _truthy(env("CRM_MOCK_CONTROLS")) if controls is None else controls
    control_token = control_token or env("CRM_MOCK_CONTROL_TOKEN")
    client_secret = client_secret or env("CRM_MOCK_CLIENT_SECRET")
    note_mode = note_mode or env("NOTE_MODE", "idempotent")
    if controls and app_env == "production":
        raise RuntimeError("CRM_MOCK_CONTROLS must not be enabled when APP_ENV=production")
    if controls and not control_token:
        raise RuntimeError("CRM_MOCK_CONTROLS needs CRM_MOCK_CONTROL_TOKEN")

    st = _State()
    key = secrets.token_bytes(32)  # cursors die with the process; that is fine for a mock
    app = FastAPI(title="tl_crm_mock")

    def sign(p: str) -> str:
        return _b64(hmac.new(key, p.encode(), hashlib.sha256).digest())

    def encode(tenant: str, last: int, cut: int) -> str:
        p = _b64(json.dumps({"t": tenant, "l": last, "c": cut}).encode())
        return f"{p}.{sign(p)}"

    def decode(cursor: str, tenant: str) -> tuple[int, int]:
        try:
            p, sig = cursor.split(".")
            d = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
            if hmac.compare_digest(sig, sign(p)) and d["t"] == tenant:
                return int(d["l"]), int(d["c"])
        except (ValueError, KeyError, TypeError):
            pass
        raise HTTPException(400, "invalid_cursor")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/oauth/token")
    async def token(body: dict[str, str]) -> dict[str, Any]:
        tenant = body.get("client_id", "")
        ok = client_secret and hmac.compare_digest(body.get("client_secret", ""), client_secret)
        if not ok or tenant not in st.events:
            raise HTTPException(401, "invalid_client")
        tok = secrets.token_urlsafe(24)
        st.tokens[tok] = (tenant, st.now() + timedelta(seconds=token_ttl))
        return {"access_token": tok, "token_type": "Bearer", "expires_in": token_ttl}

    async def gate(
        request: Request, authorization: str | None = Header(None)
    ) -> tuple[str, list[dict[str, Any]]]:
        """Authenticate, then run the fault script; returns (tenant, deferred actions)."""
        tok = (authorization or "").removeprefix("Bearer ")
        ent = st.tokens.get(tok)
        if not ent or ent[1] <= st.now():
            raise HTTPException(401, "unauthorized")
        tenant, method, path = ent[0], request.method, request.url.path
        st.calls[f"{method} {path}"] = st.calls.get(f"{method} {path}", 0) + 1
        post: list[dict[str, Any]] = []
        for i, r in enumerate((st.script or {}).get("rules", [])):
            m = r["match"]
            if not (
                fnmatch.fnmatchcase(method, m.get("method", "*"))
                and fnmatch.fnmatchcase(path, m.get("path", "*"))
                and m.get("tenant_id", tenant) == tenant
            ):
                continue
            n = st.hits[i] = st.hits.get(i, 0) + 1
            if n not in m.get("nth", [n]):
                continue
            a = r["action"]
            if a["type"] == "status":
                raise HTTPException(a["status"], "fault", a.get("headers"))
            if a["type"] == "expire_auth":
                del st.tokens[tok]
                raise HTTPException(401, "token_expired")
            if a["type"] == "delay":
                await asyncio.sleep(a["delay_ms"] / 1000)
            else:
                post.append(a)
        return tenant, post

    v1 = APIRouter(prefix="/v1")

    @v1.get("/events")
    async def events(
        g: tuple[str, list[dict[str, Any]]] = Depends(gate),
        cursor: str | None = None,
        limit: int = 100,
        cut: int | None = None,
    ) -> dict[str, Any]:
        tenant, post = g
        limit = max(1, min(limit, 200))
        evs = st.events.get(tenant, [])
        top = evs[-1]["known_seq"] if evs else 0
        last, cut_seq = (
            decode(cursor, tenant) if cursor else (0, top if cut is None else min(cut, top))
        )
        rows = [e for e in evs if last < e["known_seq"] <= cut_seq]
        page, more = rows[:limit], len(rows) > limit
        out = page
        for a in post:
            if a["type"] == "repeat_events":
                out = [e for e in out for _ in range(a.get("count", 2))]
            elif a["type"] == "reorder_events":
                out = out[::-1]
        return {
            "events": out,
            "next_cursor": encode(tenant, page[-1]["known_seq"], cut_seq) if more else None,
            "cut": cut_seq,
            "has_more": more,
        }

    def receipt(n: dict[str, Any], created: bool) -> dict[str, Any]:
        return {
            "receipt_id": n["receipt_id"],
            "external_ref": n["external_ref"],
            "created": created,
            "updated_at": n["updated_at"],
        }

    def store(tenant: str, ref: str, body: dict[str, Any]) -> dict[str, Any]:
        st.seq += 1
        n = {
            "receipt_id": f"rcpt-{st.seq}",
            "external_ref": ref,
            "body": body,
            "updated_at": _z(st.now()),
        }
        st.notes.setdefault(tenant, {})[ref] = n
        return n

    @v1.put("/notes/{ref}")
    async def put_note(
        ref: str,
        body: dict[str, Any],
        response: Response,
        g: tuple[str, list[dict[str, Any]]] = Depends(gate),
    ) -> dict[str, Any]:
        tenant, post = g
        n = st.notes.get(tenant, {}).get(ref)
        if n and n["body"] != body:
            raise HTTPException(409, "body_mismatch")
        created = n is None
        n = n or store(tenant, ref, body)
        for a in post:
            if a["type"] == "timeout_after_commit":  # committed above; the answer never arrives
                await asyncio.sleep(a.get("hold_ms", 30000) / 1000)
                raise HTTPException(504, "timeout_after_commit")
        response.status_code = 201 if created else 200
        return receipt(n, created)

    @v1.get("/notes/{ref}")
    async def get_note(
        ref: str, g: tuple[str, list[dict[str, Any]]] = Depends(gate)
    ) -> dict[str, Any]:
        n = st.notes.get(g[0], {}).get(ref)
        if not n:
            raise HTTPException(404, "not_found")
        return receipt(n, False)

    if note_mode == "non_idempotent":  # no external ref honored: every call is a new note

        @v1.get("/notes")
        async def search_notes(
            external_ref: str, g: tuple[str, list[dict[str, Any]]] = Depends(gate)
        ) -> dict[str, Any]:  # best-effort lookup by the ref carried in the note body (doc 07 s7)
            notes = st.notes.get(g[0], {}).values()
            return {
                "notes": [
                    receipt(n, False)
                    for n in notes
                    if n["body"].get("external_ref") == external_ref
                ]
            }

        @v1.post("/notes", status_code=201)
        async def post_note(
            body: dict[str, Any], g: tuple[str, list[dict[str, Any]]] = Depends(gate)
        ) -> dict[str, Any]:
            n = store(g[0], f"auto-{st.seq + 1}", body)
            for a in g[1]:
                if a["type"] == "timeout_after_commit":  # stored; the answer never arrives
                    await asyncio.sleep(a.get("hold_ms", 30000) / 1000)
                    raise HTTPException(504, "timeout_after_commit")
            return receipt(n, True)

    app.include_router(v1)

    if controls and app_env in ("demo", "test"):

        def authed(x_control_token: str | None = Header(None)) -> None:
            if not hmac.compare_digest(x_control_token or "", control_token or ""):
                raise HTTPException(401, "bad_control_token")

        ctl = APIRouter(dependencies=[Depends(authed)])

        @ctl.post("/_fixtures/load")
        async def load(body: dict[str, str]) -> dict[str, str]:
            if body.get("name") != "golden":
                raise HTTPException(422, "unknown fixture set")
            st.events = load_golden()
            return {"loaded": "golden"}

        @ctl.get("/_fixtures/state")
        async def state() -> dict[str, Any]:
            return {"events": st.events, "notes": st.notes, "calls": st.calls}

        @ctl.post("/_fixtures/clock")
        async def clock(body: dict[str, Any]) -> dict[str, str]:
            if "now" in body:
                st.offset = _t(body["now"]) - datetime.now(UTC)
            st.offset += timedelta(seconds=body.get("advance_seconds", 0))
            return {"now": _z(st.now())}

        @ctl.post("/_fixtures/reset")
        async def reset() -> dict[str, str]:
            st.reset()
            return {"reset": "ok"}

        @ctl.put("/_faults")
        async def put_faults(body: dict[str, Any]) -> dict[str, Any]:
            if any(r.get("action", {}).get("type") not in ACTIONS for r in body.get("rules", [])):
                raise HTTPException(422, "unknown action")
            st.script, st.hits = body, {}
            return body

        @ctl.get("/_faults")
        async def get_faults() -> dict[str, Any]:
            return {"script": st.script, "hits": st.hits}

        @ctl.delete("/_faults")
        async def clear_faults() -> dict[str, str]:
            st.script, st.hits = None, {}
            return {"cleared": "ok"}

        app.include_router(ctl)

    return app
