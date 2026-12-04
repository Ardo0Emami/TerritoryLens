"""B3: principals.home_tenant_id (tenant discovery without a cross-tenant RLS read, Q2) and
plan terms on plan_assignments (the decision core needs plan_id and target_contacts)."""

from alembic import op
from sqlalchemy import text

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        text("ALTER TABLE principals ADD COLUMN home_tenant_id text REFERENCES tenants(id)")
    )
    conn.execute(text("ALTER TABLE plan_assignments ADD COLUMN plan_id text NOT NULL DEFAULT ''"))
    conn.execute(
        text(
            "ALTER TABLE plan_assignments ADD COLUMN target_contacts int NOT NULL DEFAULT 1 "
            "CHECK (target_contacts >= 1)"
        )
    )
    conn.execute(text("ALTER TABLE plan_assignments ALTER COLUMN plan_id DROP DEFAULT"))
    conn.execute(text("ALTER TABLE plan_assignments ALTER COLUMN target_contacts DROP DEFAULT"))
