import pytest
from sqlalchemy import create_engine, text

pytestmark = pytest.mark.integration

CORE_TABLES = {
    "tenants",
    "brands",
    "territories",
    "principals",
    "memberships",
    "territory_assignments",
    "providers",
    "provider_territories",
    "plan_assignments",
    "event_revisions",
    "quarantined_records",
    "provider_state",
    "feed_checkpoints",
    "policy_versions",
    "policy_drafts",
    "policy_pointer",
    "snapshots",
    "snapshot_rows",
    "snapshot_pointer",
    "previews",
    "decisions",
    "audit_log",
    "outbox",
    "delivery_attempts",
    "import_jobs",
    "simulations",
    "simulation_results",
    "feature_flags",
}


def test_migrate_from_empty_then_rerun_is_noop(pg):
    db = pg.create_db(migrate=False)
    pg.upgrade(db)
    pg.upgrade(db)
    with create_engine(pg.url("migrator", db)).connect() as c:
        tables = {
            r[0]
            for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        }
        assert CORE_TABLES <= tables
        assert c.execute(text("SELECT count(*) FROM alembic_version")).scalar() == 1


def test_roles_are_non_owner_and_cannot_bypass_rls(pg):
    with create_engine(pg.url("migrator", pg.main)).connect() as c:
        for role in ("tl_app", "tl_worker"):
            assert (
                c.execute(
                    text(
                        "SELECT NOT rolbypassrls AND NOT rolsuper AND NOT rolcreaterole "
                        "FROM pg_roles WHERE rolname = :r"
                    ),
                    {"r": role},
                ).scalar()
                is True
            )
        owners = {
            r[0]
            for r in c.execute(
                text("SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname = 'public'")
            )
        }
        assert owners == {"tl_migrator"}


def test_rls_catalog_every_tenant_table_is_forced_with_both_clauses(pg):
    with create_engine(pg.url("migrator", pg.main)).connect() as c:
        bad = c.execute(
            text("""
            SELECT c.relname FROM pg_class c
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname IN ('tenant_id')
            WHERE c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace AND NOT (
              c.relforcerowsecurity AND EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid
                AND p.polqual IS NOT NULL AND p.polwithcheck IS NOT NULL))""")
        )
        assert [r[0] for r in bad] == []
        public_grants = c.execute(
            text(
                "SELECT count(*) FROM information_schema.role_table_grants "
                "WHERE grantee = 'PUBLIC' AND table_schema = 'public'"
            )
        ).scalar()
        assert public_grants == 0
