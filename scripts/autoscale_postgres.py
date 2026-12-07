"""A singleton session lock and a separate short queue transaction per durable decision."""
from contextlib import contextmanager
import json

from sqlalchemy import text

from .autoscale_policy import Queue


SCALE_LOCK = "SELECT pg_try_advisory_lock(154632112, 1)"
QUEUE_LOCK = "SELECT pg_advisory_xact_lock(154632111, 1)"
SLOT_PROFILE = '{"mode":"bounded-process-worker-v1"}'
STATE_READ = "SELECT document FROM optimization_scaling_state WHERE id=1"


class PostgresScaleState:
    def __init__(self, engine):
        self.engine = engine

    @contextmanager
    def exclusive(self):
        with self.engine.connect() as connection:
            acquired = connection.scalar(text(SCALE_LOCK))
            connection.commit()
            try:
                yield ScaleSession(connection) if acquired else None
            finally:
                if acquired:
                    connection.rollback()
                    connection.execute(text("SELECT pg_advisory_unlock(154632112, 1)"))
                    connection.commit()


class ScaleSession:
    def __init__(self, connection):
        self.connection = connection

    def sql(self, statement, **values):
        return self.connection.execute(text(statement), values)

    def read(self):
        self.sql("SET LOCAL statement_timeout='3s'")
        document = self.sql(STATE_READ).scalar_one()
        now = self.sql("SELECT extract(epoch from clock_timestamp())").scalar_one()
        self.connection.commit()
        return document, float(now)

    def queue(self, expected_slots, ready_slots=None, *, transitioning=False):
        self.sql("SET LOCAL statement_timeout='3s'")
        policy = self.sql("SELECT pilot,mixed FROM optimization_worker_policy WHERE id=1").one()
        slots = self.sql("""SELECT id,lab,draining,
            ready_at >= clock_timestamp() - interval '14 seconds' AS ready
            FROM optimization_worker_slots ORDER BY id""").all()
        if (policy != (True, False) or [row.id for row in slots] != list(range(1, expected_slots + 1))
                or any(row.lab != json.loads(SLOT_PROFILE) for row in slots[1:])
                or not transitioning and any(row.draining for row in slots)):
            raise RuntimeError("Autoscaler requires the migrated exclusive V2 profile and contiguous slots")
        waiting, oldest, running, blocked = self.sql("""SELECT
            count(*) FILTER(WHERE j.state='WAITING'),
            coalesce(extract(epoch from clock_timestamp()-min(o.fecha_inicio) FILTER(WHERE j.state='WAITING')),0),
            count(*) FILTER(WHERE j.state='RUNNING'),
            count(*) FILTER(WHERE j.state='RECOVERY_BLOCKED')
            FROM optimization_worker_jobs j JOIN optimizaciones o ON o.id_optimizacion=j.comparison_id
            WHERE j.state <> 'TERMINAL'""").one()
        orphaned = self.sql("""SELECT count(*) FROM optimizaciones o WHERE o.estado='EN_EJECUCION'
            AND NOT EXISTS (SELECT 1 FROM optimization_worker_jobs j WHERE j.comparison_id=o.id_optimizacion)""").scalar_one()
        mean = self.sql("""SELECT coalesce(avg(elapsed),0) FROM (
           SELECT extract(epoch from a.closed_at-a.started_at) AS elapsed
           FROM optimization_worker_attempts a JOIN optimization_worker_jobs j USING(comparison_id)
           WHERE a.closed_at >= clock_timestamp() - interval '15 minutes' AND a.closure='JOINED' AND j.kind='V2'
           ORDER BY a.closed_at DESC LIMIT 128) recent""").scalar_one()
        connections = self.sql("""SELECT count(*) FROM pg_stat_activity
            WHERE datname=current_database() AND backend_type='client backend'""").scalar_one()
        self.connection.commit()
        return Queue(waiting, max(0, float(oldest)), running, blocked + orphaned,
                     sum(bool(row.ready) for row in slots[:ready_slots]), float(mean), connections)

    def write(self, document, event=None, *, prepare=None, reconcile=None, move_to_patch=False):
        with self.connection.begin():
            self.sql("SET LOCAL lock_timeout='500ms'")
            self.sql("SET LOCAL statement_timeout='3s'")
            if prepare or reconcile or move_to_patch:
                self.sql(QUEUE_LOCK)
            if prepare is not None and prepare.axis == "worker":
                if prepare.target.worker > prepare.before.worker:
                    self.sql("""INSERT INTO optimization_worker_slots (id, lab, draining)
                        VALUES (:target, CAST(:profile AS jsonb), true)""",
                        target=prepare.target.worker, profile=SLOT_PROFILE)
                else:
                    self.sql("UPDATE optimization_worker_slots SET draining=true")
            if move_to_patch or reconcile is not None and reconcile[1] < reconcile[0]:
                self._require_drained()
            if reconcile is not None:
                self.sql("DELETE FROM optimization_worker_slots WHERE id > :target", target=reconcile[1])
                self.sql("UPDATE optimization_worker_slots SET draining=false WHERE draining")
            self.sql("UPDATE optimization_scaling_state SET document=CAST(:doc AS jsonb) WHERE id=1",
                     doc=json.dumps(document, allow_nan=False))
            if event:
                self.sql("INSERT INTO optimization_scaling_event(detail) VALUES(CAST(:event AS jsonb))",
                         event=json.dumps(event, allow_nan=False))

    def _require_drained(self):
        if self.sql("""SELECT EXISTS(SELECT 1 FROM optimization_worker_slots WHERE NOT draining)
            OR EXISTS(SELECT 1 FROM optimization_worker_jobs WHERE slot IS NOT NULL)
            OR EXISTS(SELECT 1 FROM optimizaciones o WHERE o.estado='EN_EJECUCION' AND NOT EXISTS(
                SELECT 1 FROM optimization_worker_jobs j WHERE j.comparison_id=o.id_optimizacion))""").scalar_one():
            raise RuntimeError("Scale-in still has active or ambiguous work")
