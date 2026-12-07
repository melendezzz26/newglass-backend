"""Process budgets for a dedicated Standard-2X dyno."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import resource

from ..application.comparison_limits import MIB
from ..application.errors import RunError
from .process_lifecycle import process_identity, process_scope
from .worker_profiles import MAX_WORKER_SLOTS, PROCESS_PROFILE


DYNO_MEMORY_MIB = 1024
ADDRESS_LIMIT = 256 * MIB
PROCESS_LIMIT = 128
ERROR = "El worker no acredita el presupuesto de procesos para Standard-2X."
CHILDREN = {
    b"from multiprocessing.resource_tracker import main;main(": "tracker",
    b"from multiprocessing.spawn import spawn_main; spawn_main(": "engine",
}


def status(pid):
    return dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines())


def family(pid):
    children = set()
    for task in Path(f"/proc/{pid}/task").iterdir():
        try:
            children.update(int(value) for value in (task / "children").read_text().split())
        except FileNotFoundError:
            continue  # Other threads may finish while the directory is read.
    return children


def hard_limit(kind, maximum):
    _, hard = resource.getrlimit(kind)
    value = maximum if hard == resource.RLIM_INFINITY else min(hard, maximum)
    resource.setrlimit(kind, (value, value))


def prepare_process_worker(lane):
    """Apply inherited OS limits before importing the worker service."""
    try:
        privileges = status("self")
        caps = int(privileges["CapPrm"], 16) | int(privileges["CapEff"], 16)
        if os.getuid() == 0 or caps & ((1 << 21) | (1 << 24)) or not 1 <= lane <= MAX_WORKER_SLOTS:
            raise ValueError("The worker must run without resource-admin privileges")
        hard_limit(resource.RLIMIT_AS, ADDRESS_LIMIT)
        hard_limit(resource.RLIMIT_NPROC, PROCESS_LIMIT)
        hard_limit(resource.RLIMIT_CORE, 0)
        cpus = sorted(os.sched_getaffinity(0))
        os.sched_setaffinity(0, {cpus[(lane - 1) % len(cpus)]})
    except (OSError, ValueError, KeyError, ZeroDivisionError) as error:
        raise RunError("RESOURCE_UNAVAILABLE", ERROR) from error


@dataclass(frozen=True)
class ProcessWorker:
    lane: int
    scope: str
    core: int
    profile = PROCESS_PROFILE

    @classmethod
    def discover(cls, lane):
        try:
            cores = os.sched_getaffinity(0)
            if len(cores) != 1 or not 1 <= lane <= MAX_WORKER_SLOTS:
                raise ValueError("Process worker affinity is not established")
            guard = cls(lane, process_scope(), next(iter(cores)))
            guard.check(admission=True)
            return guard
        except (OSError, ValueError, KeyError) as error:
            raise RunError("RESOURCE_UNAVAILABLE", ERROR) from error

    def check(self, *, admission=False):
        try:
            parent = os.getpid()
            if self.scope != process_scope():
                raise ValueError("Process scope changed")
            children = {}
            memory = self._read(parent)[0]
            for pid in family(parent):
                identity = process_identity(pid)
                if identity is None:
                    continue
                try:
                    args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                    if not args[0]:
                        continue  # The child exited and awaits reaping.
                    command = args[args.index(b"-c") + 1] if b"-c" in args else b""
                    kind = next((kind for prefix, kind in CHILDREN.items() if command.startswith(prefix)), None)
                    rss, ticks = self._read(pid)
                    nested = family(pid)
                except (FileNotFoundError, ProcessLookupError):
                    continue
                if process_identity(pid) != identity:
                    continue
                if not kind or kind in children or nested or admission and kind == "engine":
                    raise ValueError("Unexpected process topology")
                memory += rss
                children[kind] = dict(pid=pid, start=identity["start_ticks"], cpu_ticks=ticks)
            return dict(lane=self.lane, cpu=self.core, rss_bytes=memory, **children)
        except (OSError, ValueError, KeyError, IndexError) as error:
            raise RunError("RESOURCE_UNAVAILABLE", ERROR) from error

    def _read(self, pid):
        for kind, maximum in ((resource.RLIMIT_AS, ADDRESS_LIMIT), (resource.RLIMIT_NPROC, PROCESS_LIMIT)):
            soft, hard = resource.prlimit(pid, kind)
            if not 0 < soft <= hard <= maximum:
                raise ValueError("Missing inherited hard limits")
        for task in Path(f"/proc/{pid}/task").iterdir():
            try:
                if os.sched_getaffinity(int(task.name)) != {self.core}:
                    raise ValueError("Worker thread left its assigned CPU")
            except ProcessLookupError:
                continue
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return max(0, int(fields[21])) * os.sysconf("SC_PAGE_SIZE"), int(fields[11]) + int(fields[12])

    @contextmanager
    def hold(self):
        import fcntl
        from tempfile import gettempdir

        with (Path(gettempdir()) / "newglass-bounded-worker.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise RunError("RESOURCE_UNAVAILABLE", ERROR) from error
            yield
