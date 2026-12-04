"""C3: grants the commit/retry paths need, decision-outbox pairing (doc 06)."""

from alembic import op
from sqlalchemy import text

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    c = op.get_bind()
    # Row locks only: SELECT ... FOR SHARE needs some UPDATE privilege. No real change is possible,
    # tl_state_cas demands state_version + 1 and tl_app cannot write that column.
    c.execute(text("GRANT UPDATE (updated_at) ON provider_state TO tl_app"))
    # POST /v1/outbox/{id}/retry resets a failed item; the dispatcher (tl_worker) owns the rest.
    c.execute(
        text(
            "GRANT UPDATE (state, attempts, next_attempt_at, error_class, last_error, "
            "lease_token, leased_until, updated_at) ON outbox TO tl_app"
        )
    )
    c.execute(
        text("""CREATE FUNCTION tl_decision_has_note() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.action = 'prioritize' AND NOT EXISTS (
       SELECT 1 FROM outbox WHERE tenant_id = NEW.tenant_id AND decision_id = NEW.decision_id
         AND operation_type = 'crm_note') THEN
    RAISE EXCEPTION 'prioritize decision % has no crm_note outbox row', NEW.decision_id
      USING ERRCODE = '23000';
  END IF;
  RETURN NULL;
END $$""")
    )
    c.execute(
        text(
            "CREATE CONSTRAINT TRIGGER decisions_have_note AFTER INSERT ON decisions "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION tl_decision_has_note()"
        )
    )
