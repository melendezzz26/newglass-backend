"""Standalone Linux service for the opt-in V2 worker pilot."""
import argparse
from contextlib import nullcontext
import logging
import os
import resource
import signal
from functools import partial
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.shared.config import database_engine_options, database_url
from .application.admission import OptimizerBusy
from .application.comparison_acceptance_v2 import SnapshotConflict
from .application.dto import RunStatus
from .application.engine_execution import ExecutionScope
from .application.errors import RunError
from .infrastructure.comparison_v2_uow import SqlComparisonPersistenceUnitOfWork
from .infrastructure.durable_ff_worker import DurableFFWork
from .infrastructure.in_process_admission import InProcessRunAdmission
from .infrastructure.isolated_worker import IsolatedWorker
from .infrastructure.parallel_lab import ParallelLab
from .infrastructure.process_worker import ProcessWorker
from .infrastructure.worker_profiles import ISOLATED_PROFILE, MAX_WORKER_SLOTS, PROCESS_PROFILE
from .infrastructure.worker_jobs import (RecoveredClaim, WorkerClaim, configure_isolated_capacity,
                                       configure_lab_capacity, enable_pilot, execution_policy, require_pilot)
from .infrastructure.worker_jobs import Job as WorkerJobRow
from .infrastructure.stale_release import auto_release_stale
from .infrastructure.worker_recovery import recover_abandoned_ff, recover_abandoned_v2
from .presentation.comparison_queue_v2 import finish_waiting, queue_limits
from .presentation.comparison_supervision_v2 import ComparisonV2Coordinator, SupervisedJob

logger = logging.getLogger(__name__)


def _seconds(name, default, *, minimum, maximum):
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        raise RuntimeError(f"{name} debe ser un número de segundos.") from None
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} debe estar entre {minimum} y {maximum} segundos.")
    return value


# NG-18: un worker ocioso consultaba la cola 4 veces por segundo (98 % de las
# sentencias medidas en la base real). Con espera exponencial de 0,25 s a 2 s
# en reposo se reduce unas 8 veces; con un trabajo activo el bucle sigue a
# 0,25 s para ver la cancelación, pero el heartbeat escribe cada segundo.
LOOP_SECONDS = .25
IDLE_MAX_SECONDS = _seconds("NEWGLASS_WORKER_IDLE_MAX_SECONDS", 2.0, minimum=.25, maximum=10)
HEARTBEAT_SECONDS = _seconds("NEWGLASS_WORKER_HEARTBEAT_SECONDS", 1.0, minimum=.25, maximum=3)
# NG-19: con un margen > 0, un fallo transitorio de la base ya no cancela el
# cálculo; solo se cancela si no hubo ningún heartbeat exitoso durante ese
# margen (< 10 s, el límite tras el que otro proceso bloquea el trabajo).
# Por defecto 0 = comportamiento contractual vigente (cancelar al primer fallo,
# cubierto por test_comparison_v2_http_restart). Se activa con la variable
# tras validar las pruebas de caída de la base en la fase de pruebas.
HEARTBEAT_GRACE_SECONDS = _seconds("NEWGLASS_WORKER_HEARTBEAT_GRACE_SECONDS", 0.0, minimum=0, maximum=9)


def cpu_ms():
    usage = [resource.getrusage(kind) for kind in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)]
    return round(1000 * sum(sample.ru_utime + sample.ru_stime for sample in usage))


class SeparatedComparisonWorker(ComparisonV2Coordinator):
    def __init__(self, unit_of_work, *, pool, max_active=1, lab=None, isolated=None, **kwargs):
        super().__init__(unit_of_work, InProcessRunAdmission(), **kwargs)
        if max_active not in (0, 1) or lab is not None and isolated is not None:
            raise ValueError("Invalid worker configuration")
        self.max_active, self.pool = max_active, pool
        self.resources = isolated or lab
        self.profile = (getattr(isolated, "profile", ISOLATED_PROFILE) if isolated is not None
                        else lab.profile if lab is not None else None)
        self.lane = isolated.lane if isolated is not None else None

    def _claim(self):
        claimed = None
        if self.resources is not None:
            self.resources.check(admission=True)
        try:
            with self.uow() as tx:
                claimed = self._claim_in_transaction(tx)
            return claimed
        except BaseException:
            if isinstance(claimed, SupervisedJob):
                claimed.lease.release()
                claimed.dispose()
            raise

    def _claim_in_transaction(self, tx):
        if not tx.comparisons_v2.lock_queue(wait=False):
            return None
        tx.session.execute(text("SET LOCAL lock_timeout = '250ms'"))
        tx.worker_jobs.block_stale()
        if recover_abandoned_v2(tx) or recover_abandoned_ff(tx):
            return None  # Commit closure evidence before the next admission/claim transaction.
        waiting = tx.worker_jobs.next_waiting(self.profile, lane=self.lane)
        if waiting is None:
            return None
        row, slot = waiting
        if row.kind == "FF":
            return self._claim_ff(tx, row, slot)
        current = tx.comparisons_v2.get(row.comparison_id)
        if not current.waiting:
            raise RunError("RECOVERY_BLOCKED", "El registro operativo y la comparación difieren.")
        try:
            self.authorize(tx, current.actor_id)
        except Exception as error:
            if getattr(error, "code", None) != "FORBIDDEN" and getattr(error, "status_code", None) != 403:
                raise
            finish_waiting(tx, current, "EXECUTION_FAILED", statistics={"queue_permission_revoked": 1})
            return None
        runner = self.runner_factory()
        runner.preflight()
        lease = self.admission.acquire_comparison(0)
        job = None
        try:
            job = SupervisedJob(current, runner, self.uow, lease, None)
            job.claim = tx.worker_jobs.claim(row, job.token, slot)
            if not tx.comparisons_v2.claim_supervisor(current.comparison_id, job.claim, job.identity):
                raise RunError("RECOVERY_BLOCKED", "No se pudo acreditar el reclamo comercial.")
            return job
        except BaseException:
            lease.release()
            if job is not None:
                job.dispose()
            raise

    def _claim_ff(self, tx, row, slot):
        tx.worker_jobs.require_durable_ff()
        identifier = row.comparison_id
        run, actor_id, execution_id = tx.runs.ff_worker_input(identifier)
        if run.status is not RunStatus.RUNNING:
            raise RunError("RECOVERY_BLOCKED", "El registro operativo y la corrida FF difieren.")
        try:
            self.authorize(tx, actor_id)
        except Exception as error:
            if getattr(error, "code", None) != "FORBIDDEN" and getattr(error, "status_code", None) != 403:
                raise
            tx.runs.fail(identifier, "PERMISSION_REVOKED", without_dispatch=True)
            tx.worker_jobs.finish_if_registered(identifier, None)
            return None
        tx.orders.require_state(run.result.problem.order_ids, "EN_OPTIMIZACION")
        runner = self.runner_factory()
        runner.preflight()
        claim = tx.worker_jobs.claim(row, uuid4().hex, slot)
        scope = ExecutionScope(comparison_id=identifier, execution_id=execution_id, method="FF")
        return DurableFFWork(scope, run.result.problem, tx.runs.residual_limits(identifier), claim, runner)

    def _start_claimed(self):
        job = self._claim()
        if job is None:
            return
        job.started_wall, job.started_cpu = monotonic(), cpu_ms()
        self.job = job
        if isinstance(job, DurableFFWork):
            self._launch_ff(job)
            return
        try:
            self._launch(job, observe=False)
        except BaseException:
            job.cancel.set()
            self._close(job)
            raise

    def _launch_ff(self, job):
        job.start(self.uow)

    def _observe_claim(self, job):
        standalone = isinstance(job, DurableFFWork)
        identifier = job.identifier if standalone else job.comparison.comparison_id
        if job.thread is not None and job.thread.is_alive():
            now = monotonic()
            last_ok = getattr(job, "heartbeat_ok_at", None)
            if last_ok is None:
                last_ok = job.heartbeat_ok_at = getattr(job, "started_wall", now)
            if now - getattr(job, "heartbeat_sent_at", 0) < HEARTBEAT_SECONDS:
                return
            job.heartbeat_sent_at = now
            try:
                with self.uow() as tx:
                    tx.session.execute(text("SET LOCAL lock_timeout = '250ms'"))
                    cancelled = tx.worker_jobs.heartbeat(identifier, job.claim)
            except SnapshotConflict:
                return  # The supervisor may be committing another result.
            except RunError:
                job.cancel.set()  # Ownership is lost: never keep computing for a fenced claim.
                raise
            except SQLAlchemyError:
                if monotonic() - last_ok < HEARTBEAT_GRACE_SECONDS:
                    logger.warning("worker_v2_heartbeat_retry comparison_id=%s", identifier)
                    return
                job.cancel.set()
                raise
            job.heartbeat_ok_at = monotonic()
            if cancelled:
                job.cancel.set()
        elif standalone or self._close_once(job) or self._close_after_own_block(job):
            report = job.runner.last_report or {}
            label = "worker_ff_returned id" if standalone else "worker_v2_closed comparison_id"
            logger.info("%s=%s wall_ms=%s cpu_ms=%s peak_rss_bytes=%s pool_limit=%s",
                        label, identifier, round((monotonic() - job.started_wall) * 1000),
                        cpu_ms() - job.started_cpu, report.get("maximum_aggregate_rss"), self.pool.size())
            if not standalone:
                job.dispose()
            self.job = None

    def _close_once(self, job):
        if not hasattr(job, "error_before_close"):
            job.error_before_close = job.error_type  # _close overwrites it on failure.
        return self._close(job)

    def _close_after_own_block(self, job):
        """NG-07: close our own job after the database blocked it during an outage.

        When PostgreSQL is unreachable for longer than HEARTBEAT_LIMIT, another
        process marks the job RECOVERY_BLOCKED and this owner's normal claim is
        refused forever, so the worker never claimed again. Here the owner is
        alive, has joined its supervisor thread and ``_close`` already verified
        its engine processes stopped. It may therefore close with a recovery
        claim for the SAME token and generation: the fencing check still
        rejects any other owner or generation.
        """
        if job.closed.is_set() or job.unsafe is False or not isinstance(job.claim, WorkerClaim) \
                or isinstance(job.claim, RecoveredClaim):
            return False
        if job.thread is not None and job.thread.is_alive():
            return False
        report = job.runner.last_report
        if report is not None and not report.get("all_workers_stopped"):
            return False
        try:
            with self.uow() as tx:
                row = tx.session.get(WorkerJobRow, job.comparison.comparison_id)
                own = (row is not None and row.state == "RECOVERY_BLOCKED"
                       and (row.owner_token, row.generation) == (job.claim.token, job.claim.generation))
        except SQLAlchemyError:
            return False
        if not own:
            return False
        logger.warning("worker_v2_self_recovery comparison_id=%s", job.comparison.comparison_id)
        job.claim = RecoveredClaim(job.claim.token, job.claim.generation)
        job.unsafe, job.error_type = False, getattr(job, "error_before_close", None)
        return self._close(job)

    def serve(self, stop):
        with self.uow() as tx:
            require_pilot(tx.session)
            slots = tx.worker_jobs.slots()
            tx.worker_jobs.require_worker_profile(slots, self.profile, self.lane)
            if self.lane is not None and execution_policy(tx.session).mixed:
                raise RunError("LAB_SCOPE_MISMATCH", "El worker no está inscrito en el entorno paralelo acreditado.")
            if isinstance(self.resources, ProcessWorker):
                driver = tx.session.connection().connection.driver_connection
                libpq = getattr(driver, "pgconn", getattr(driver, "info", None))
                logger.info(
                    "bounded_worker_attested profile=%s dyno=%s memory_mib=%s slots=%s pilot=true mixed=false "
                    "tls=%s address_limit=%s process_limit=%s core_limit=%s %s",
                    self.resources.profile["mode"], os.getenv("DYNO"), os.getenv("NEWGLASS_DYNO_MEMORY_MIB"),
                    len(slots), getattr(libpq, "ssl_in_use", None), resource.getrlimit(resource.RLIMIT_AS),
                    resource.getrlimit(resource.RLIMIT_NPROC), resource.getrlimit(resource.RLIMIT_CORE),
                    self.resources.check(admission=True),
                )
        logger.info("worker_v2_ready max_active=%s pool_limit=%s", self.max_active, self.pool.size())
        stopping_at = None
        maintenance_at = monotonic() + 15
        sample_at = monotonic()
        registration_at = monotonic()
        healthy = True
        idle_delay = LOOP_SECONDS
        release_at = monotonic()
        try:
            while True:
                if stop.is_set():
                    if self.job is None:
                        break
                    if stopping_at is None:
                        self.job.cancel.set()
                        stopping_at = monotonic() + 15
                    if monotonic() >= stopping_at:
                        break
                try:
                    if self.resources is None and not stop.is_set() and monotonic() >= registration_at:
                        with self.uow() as tx:
                            tx.session.execute(text("SET LOCAL lock_timeout = '250ms'"))
                            tx.worker_jobs.ready(self.lane or 1)
                        registration_at = monotonic() + 4
                    if self.resources is not None and monotonic() >= sample_at:
                        sample_at = monotonic() + 1
                        try:
                            sample = self.resources.check()
                            healthy = True
                            if isinstance(self.resources, ProcessWorker):
                                identifier = self.job.comparison.comparison_id if self.job is not None else None
                                logger.info("bounded_worker_resources comparison_id=%s %s", identifier, sample)
                                if not stop.is_set() and monotonic() >= registration_at:
                                    with self.uow() as tx:
                                        tx.session.execute(text("SET LOCAL lock_timeout = '250ms'"))
                                        tx.worker_jobs.ready(self.lane)
                                    registration_at = monotonic() + 4
                            else:
                                logger.info("parallel_host_resources %s", sample)
                        except RunError:
                            healthy = False
                            if self.job is not None:
                                self.job.cancel.set()
                            logger.warning("parallel_host_resource_stop")
                    if monotonic() >= maintenance_at:
                        maintenance_at = monotonic() + 15
                        with self.uow() as tx:
                            tx.session.execute(text("SET LOCAL lock_timeout = '250ms'"))
                            tx.worker_jobs.block_stale()
                            tx.worker_jobs.progress.purge_expired()
                    if self.job is None and monotonic() >= release_at:
                        # NG-06: free slots held by owners that vanished on another dyno.
                        release_at = monotonic() + 30
                        with self.uow() as tx:
                            tx.session.execute(text("SET LOCAL lock_timeout = '250ms'"))
                            auto_release_stale(tx)
                    if self.job is not None:
                        idle_delay = LOOP_SECONDS
                        self._observe_claim(self.job)
                    elif self.max_active and healthy:
                        self._start_claimed()
                        idle_delay = LOOP_SECONDS if self.job is not None else min(idle_delay * 2, IDLE_MAX_SECONDS)
                except (OptimizerBusy, SnapshotConflict):
                    pass
                except (RunError, SQLAlchemyError) as error:
                    reason = error.code if isinstance(error, RunError) else type(error).__name__
                    logger.warning("worker_v2_deferred reason=%s", reason)
                    if reason == "LAB_SCOPE_MISMATCH":
                        break
                if stop.is_set():
                    # Pulse ownership during orderly cancellation until a verified close.
                    sleep(LOOP_SECONDS)
                else:
                    stop.wait(idle_delay if self.job is None else LOOP_SECONDS)
        finally:
            if isinstance(self.job, DurableFFWork):
                self.job.cancel.set()
                if self.job.thread is not None and self.job.thread.ident is not None:
                    self.job.thread.join(timeout=15)
            else:
                self.shutdown()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--enable-pilot", action="store_true", help="Enable the worker profile on a drained database and exit")
    flags.add_argument("--enable-mixed", action="store_true", help="Enable distributed FF/V1/V2 admission on a drained database")
    flags.add_argument("--lab-capacity", type=int, choices=(1, 2), help="Configure global slots on drained local PostgreSQL")
    flags.add_argument("--lab-worker", type=int, choices=(1, 2), help="Run one enrolled Linux laboratory candidate")
    flags.add_argument("--isolated-capacity", type=int, choices=(1, 2), help="Change isolated V2 capacity on drained local PostgreSQL")
    flags.add_argument("--isolated-worker", type=int, choices=(1, 2), help="Run one worker in a dedicated kernel cgroup")
    flags.add_argument("--bounded-worker", type=int, choices=range(1, MAX_WORKER_SLOTS + 1), help=argparse.SUPPRESS)
    flags.add_argument("--bounded-capacity", type=int, choices=(1, 2), help="Configure bounded workers on local PostgreSQL")
    parser.add_argument("--lab-slice", help="Name of the dedicated cgroup v2 slice for both laboratory candidates")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    url = database_url()
    target = make_url(url)
    if target.get_backend_name() != "postgresql":
        parser.error("El worker requiere PostgreSQL.")
    local = target.host in ("127.0.0.1", "::1", "localhost")
    capacity = args.isolated_capacity or args.bounded_capacity
    if (args.enable_pilot or args.enable_mixed or args.lab_capacity or args.lab_worker or capacity) and not local:
        parser.error("La activación del piloto requiere PostgreSQL local de loopback.")
    fixed_lane = args.isolated_worker or args.bounded_worker
    if (capacity or fixed_lane) and (
            {"host", "hostaddr", "service"} & target.query.keys()
            or any(os.getenv(name) for name in ("PGHOSTADDR", "PGSERVICE"))):
        parser.error("El perfil aislado no admite reenrutamiento de PostgreSQL.")
    if fixed_lane and not local and (target.query.get("sslmode") != "verify-full"
                                                or not target.query.get("sslrootcert")):
        parser.error("El worker aislado remoto requiere TLS verify-full y una CA explícita.")
    needs_lab = args.lab_capacity == 2 or args.lab_worker is not None
    if needs_lab != bool(args.lab_slice):
        parser.error("Indica la slice de laboratorio para inscribir un worker o habilitar dos plazas.")
    lab = ParallelLab.discover(args.lab_slice) if needs_lab else None
    isolated = IsolatedWorker.discover(args.isolated_worker) if args.isolated_worker else None
    if args.bounded_worker:
        isolated = ProcessWorker.discover(args.bounded_worker)
    options = database_engine_options(url)
    options.setdefault("connect_args", {}).setdefault("connect_timeout", 3)
    if fixed_lane and not local:
        options["connect_args"]["gssencmode"] = "disable"
    engine = create_engine(url, **{**options, "pool_size": 2, "max_overflow": 0, "pool_timeout": 2})
    uow = partial(SqlComparisonPersistenceUnitOfWork, sessionmaker(engine))
    try:
        if args.enable_pilot or args.enable_mixed:
            with uow() as tx:
                adopted = enable_pilot(tx, mixed=args.enable_mixed)
            logger.info("worker_v2_pilot_enabled adopted=%s", adopted)
            return
        if args.lab_capacity is not None:
            with uow() as tx:
                configure_lab_capacity(tx, lab.profile if lab is not None else None)
            logger.info("worker_lab_capacity=%s", args.lab_capacity)
            return
        if capacity is not None:
            with uow() as tx:
                configure_isolated_capacity(tx, enabled=capacity == 2,
                                            profile=PROCESS_PROFILE if args.bounded_capacity else ISOLATED_PROFILE)
            logger.info("worker_fixed_lane_capacity=%s", capacity)
            return
        stop = Event()
        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, lambda *_: stop.set())
        guard = isolated.hold() if isolated is not None else lab.lane(args.lab_worker) if lab is not None else nullcontext()
        with guard:
            SeparatedComparisonWorker(uow, pool=engine.pool, max_active=queue_limits()["max_active"],
                                      lab=lab, isolated=isolated).serve(stop)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
