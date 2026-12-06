"""Revoke the service role's privileges on internal coordination objects."""

from alembic import op


revision = "s2sec02a001"
down_revision = "s2conc01a500"
branch_labels = depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("""DO $$ DECLARE table_name text; BEGIN
        IF to_regrole('service_role') IS NOT NULL THEN
            REVOKE ALL PRIVILEGES ON TABLE
                public.optimization_progress_events,
                public.optimization_progress_streams,
                public.optimization_stock_protections,
                public.optimization_worker_attempts,
                public.optimization_worker_jobs,
                public.optimization_worker_policy,
                public.optimization_worker_slots
            FROM service_role;
            REVOKE ALL PRIVILEGES ON SEQUENCE public.optimization_scaling_event_id_seq
                FROM service_role;
            FOREACH table_name IN ARRAY ARRAY[
                'optimization_progress_events', 'optimization_progress_streams',
                'optimization_stock_protections', 'optimization_worker_attempts', 'optimization_worker_jobs',
                'optimization_worker_policy', 'optimization_worker_slots',
                'optimization_scaling_state', 'optimization_scaling_event'
            ] LOOP
                IF has_table_privilege('service_role', 'public.' || table_name,
                       'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                   OR has_any_column_privilege('service_role', 'public.' || table_name,
                       'SELECT,INSERT,UPDATE,REFERENCES') THEN
                    RAISE EXCEPTION 'Unexpected effective service_role privilege on %', table_name;
                END IF;
            END LOOP;
            IF has_sequence_privilege('service_role', 'public.optimization_scaling_event_id_seq',
                   'SELECT,UPDATE,USAGE') THEN
                RAISE EXCEPTION 'Unexpected effective service_role privilege on scaling event sequence';
            END IF;
        END IF;
    END $$""")


def downgrade():
    raise RuntimeError("Do not reinstate broad service_role privileges. Recover with a forward change.")
