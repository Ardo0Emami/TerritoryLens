"""Authentication and the authorization pipeline (doc 04 sections 1-2)."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from fastapi import Request
from sqlalchemy import Connection, text
from tl_platform.db import tenant_tx
from tl_platform.ports import Unauthenticated

from tl_api.errors import ApiError, not_found


@dataclass(frozen=True, slots=True)
class Actor:
    principal_id: str
    subject: str
    issuer: str
    auth_mode: str
    tenant_id: str


@dataclass(frozen=True, slots=True)
class AuthContext:
    """Resolved per request from memberships and assignments; never cached, never from claims."""

    actor: Actor
    roles: frozenset[str]
    territories: frozenset[str]
    brand_id: str | None


def authenticate(request: Request) -> Actor:
    st = request.app.state
    unauth = ApiError(
        401, "unauthenticated", "Authentication required.", None, {"WWW-Authenticate": "Bearer"}
    )
    try:
        ident = st.verifier.verify(request.headers)
    except Unauthenticated:
        raise unauth from None
    with st.engine.connect() as c:  # principals is global (no RLS); gives the home tenant (Q2)
        row = c.execute(
            text(
                "SELECT principal_id::text, home_tenant_id FROM principals "
                "WHERE issuer = :i AND subject = :s AND kind = 'user'"
            ),
            {"i": ident.issuer, "s": ident.subject},
        ).first()
    if row is None or row[1] is None:
        raise unauth
    return Actor(row[0], ident.subject, ident.issuer, ident.auth_mode, row[1])


@contextmanager
def authorized(
    request: Request, actor: Actor, *any_of: str
) -> Iterator[tuple[Connection, AuthContext]]:
    """Open the tenant transaction, resolve memberships, check the role (403 only here)."""
    with tenant_tx(request.app.state.engine, actor.tenant_id) as conn:
        p = {"t": actor.tenant_id, "p": actor.principal_id}
        mem = conn.execute(
            text(
                "SELECT role, brand_id FROM memberships WHERE tenant_id = :t "
                "AND principal_id = CAST(:p AS uuid) AND revoked_at IS NULL ORDER BY brand_id"
            ),
            p,
        ).all()
        terr = conn.execute(
            text(
                "SELECT a.territory_id FROM territory_assignments a JOIN memberships m "
                "ON m.tenant_id = a.tenant_id AND m.membership_id = a.membership_id "
                "WHERE a.tenant_id = :t AND m.principal_id = CAST(:p AS uuid) "
                "AND m.revoked_at IS NULL"
            ),
            p,
        ).all()
        ctx = AuthContext(
            actor,
            frozenset(r[0] for r in mem),
            frozenset(r[0] for r in terr),
            mem[0][1] if mem else None,
        )
        if any_of and not ctx.roles & set(any_of):
            raise ApiError(403, "forbidden", "Not allowed.", {"required_role": any_of[0]})
        yield conn, ctx


def authorize(ctx: AuthContext, territory_id: str) -> None:
    """Scope check, run at every list page, detail read, preview and cursor continuation."""
    if territory_id not in ctx.territories:
        raise not_found()
