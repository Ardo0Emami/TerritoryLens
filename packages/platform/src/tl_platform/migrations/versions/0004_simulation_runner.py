"""D1: simulation runner columns (doc 09): `pins` carries the frozen inputs (baseline
rules, per-territory snapshot, feed state, top-K); `leased_until` requeues a dead worker's job."""

from alembic import op
from sqlalchemy import text

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    c = op.get_bind()
    c.execute(
        text("ALTER TABLE simulations ADD COLUMN pins jsonb, ADD COLUMN leased_until timestamptz")
    )
    c.execute(text("GRANT UPDATE (leased_until) ON simulations TO tl_worker"))
