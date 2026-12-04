"""Variable V2 capacity and a durable, serialized autoscaling plan."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "s2conc01a500"
down_revision = "s2conc01b400"
branch_labels = depends_on = None

SLOTS = "optimization_worker_slots"
JOBS = "optimization_worker_jobs"
SLOT_CHECK = "ck_optimization_worker_slot_config"
JOB_CHECK = "ck_optimization_worker_job_slot"
EXCLUSION = "ex_optimization_worker_exclusive_legacy"


def rules(*, variable):
    id_rule = "id BETWEEN 2 AND 32" if variable else "id = 2"
    job_rule = "slot BETWEEN 1 AND 32" if variable else "slot IN (1, 2)"
    legacy_upper = "NULL" if variable else "3"
    op.drop_constraint(SLOT_CHECK, SLOTS, type_="check")
    op.create_check_constraint(SLOT_CHECK, SLOTS, f"(id = 1 AND lab IS NULL) OR "
                               f"({id_rule} AND lab IS NOT NULL AND jsonb_typeof(lab) = 'object')")
    op.drop_constraint(JOB_CHECK, JOBS, type_="check")
    op.create_check_constraint(JOB_CHECK, JOBS, f"(state IN ('RUNNING', 'RECOVERY_BLOCKED') AND "
        f"slot IS NOT NULL AND {job_rule} AND (slot = 1 OR kind = 'V2') AND owner_token IS NOT NULL "
        "AND heartbeat_at IS NOT NULL) OR (state IN ('WAITING', 'TERMINAL') AND slot IS NULL)")
    op.execute(f"ALTER TABLE {JOBS} DROP CONSTRAINT {EXCLUSION}")
    op.execute(f"ALTER TABLE {JOBS} ADD CONSTRAINT {EXCLUSION} EXCLUDE USING gist "
        f"((CASE WHEN slot IS NULL THEN NULL ELSE int4range(slot, "
        f"CASE WHEN kind = 'V2' THEN slot + 1 ELSE {legacy_upper} END) END) WITH &&)")


def upgrade():
    rules(variable=True)
    op.add_column(SLOTS, sa.Column("draining", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column(SLOTS, sa.Column("ready_at", sa.DateTime(timezone=True)))
    op.create_table("optimization_scaling_state",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("document", JSONB(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_optimization_scaling_state_singleton"))
    op.execute("INSERT INTO optimization_scaling_state VALUES (1, '{}')")
    op.create_table("optimization_scaling_event",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.Column("detail", JSONB(), nullable=False))
    for table in ("optimization_scaling_state", "optimization_scaling_event"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC")
        for role in ("anon", "authenticated", "service_role"):
            op.execute(f"""DO $$ BEGIN
                IF to_regrole('{role}') IS NOT NULL THEN
                    EXECUTE 'REVOKE ALL ON {table} FROM {role}';
                END IF;
            END $$""")


def downgrade():
    op.execute(f"""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM {SLOTS} WHERE id > 2 OR draining)
            OR EXISTS (SELECT 1 FROM optimization_scaling_state WHERE document ? 'pending') THEN
            RAISE EXCEPTION 'Drain and reconcile autoscaling before downgrading';
        END IF;
    END $$""")
    rules(variable=False)
    op.drop_column(SLOTS, "ready_at")
    op.drop_column(SLOTS, "draining")
    op.drop_table("optimization_scaling_event")
    op.drop_table("optimization_scaling_state")
