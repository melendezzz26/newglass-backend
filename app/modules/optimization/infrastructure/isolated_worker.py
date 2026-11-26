"""Attest a dedicated Linux cgroup for one worker and its descendants."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path

from ..application.comparison_limits import MIB
from ..application.errors import RunError
from .parallel_lab import ParallelLab, counters, pressure
from .process_lifecycle import process_scope
from .resource_runtime import configured_policy


ISOLATED_PROFILE = {"mode": "isolated-worker-v1"}
CGROUP_ROOT = Path("/sys/fs/cgroup")
ISOLATED_ERROR = "El worker no acredita un cgroup Linux aislado con límites de recursos."


@dataclass(frozen=True)
class IsolatedWorker:
    lane: int
    location: Path
    path: Path
    identity: tuple

    @classmethod
    def discover(cls, lane):
        try:
            if type(lane) is not int or lane not in (1, 2):
                raise ValueError("Invalid worker lane")
            location = ParallelLab.membership()
            path = CGROUP_ROOT / location.relative_to("/")
            worker = cls(lane, location, path, cls._limits(path))
            worker.check(admission=True)
            return worker
        except (OSError, ValueError, KeyError, IndexError) as error:
            raise RunError("RESOURCE_UNAVAILABLE", ISOLATED_ERROR) from error

    @staticmethod
    def _limits(path):
        memory = int((path / "memory.max").read_text())
        quota, period = map(int, (path / "cpu.max").read_text().split())
        tasks = int((path / "pids.max").read_text())
        budget = configured_policy().budget.aggregate_rss_bytes
        if (not 512 * MIB <= memory <= 4096 * MIB or not 0 < quota == period
                or not 24 <= tasks <= 256 or budget + max(64 * MIB, memory // 10) > memory
                or (path / "memory.swap.max").read_text().strip() != "0"):
            raise ValueError("Invalid hard worker bounds")
        for parent in path.parents:
            if not parent.is_relative_to(CGROUP_ROOT):
                break
            # Visible common parents must have room for both slots, even
            # when each child advertises an adequate individual limit.
            for name, minimum in (("memory.max", 2 * memory), ("pids.max", 2 * tasks)):
                limit = parent / name
                if limit.exists():
                    value = limit.read_text().strip()
                    if value != "max" and int(value) < minimum:
                        raise ValueError("Smaller ancestor limit")
            cpu = parent / "cpu.max"
            if cpu.exists():
                parent_quota, parent_period = cpu.read_text().split()
                if parent_quota != "max" and int(parent_quota) * period < 2 * quota * int(parent_period):
                    raise ValueError("Smaller ancestor quota")
        events = counters(path / "memory.events")
        return process_scope(), path.stat().st_ino, memory, quota, period, tasks, events["oom"], events["oom_kill"]

    def check(self, *, admission=False):
        try:
            if ParallelLab.membership() != self.location or self._limits(self.path) != self.identity:
                raise ValueError("Worker isolation changed")
            sample = self.sample()
            _, _, memory, _, _, tasks, _, _ = self.identity
            if (sample["memory_current"] * 100 >= memory * (80 if admission else 90)
                    or sample["pids_current"] + (8 if admission else 1) >= tasks
                    or admission and sample["cpu_pressure"] >= 75):
                raise ValueError("Worker resource pressure")
            return sample
        except (OSError, ValueError, KeyError, IndexError) as error:
            raise RunError("RESOURCE_UNAVAILABLE", ISOLATED_ERROR) from error

    def sample(self):
        cpu = counters(self.path / "cpu.stat")
        memory = counters(self.path / "memory.events")
        return dict(memory_current=int((self.path / "memory.current").read_text()),
                    memory_peak=int((self.path / "memory.peak").read_text()),
                    pids_current=int((self.path / "pids.current").read_text()),
                    cpu_us=cpu["usage_usec"], throttled_us=cpu["throttled_usec"],
                    cpu_pressure=pressure(self.path / "cpu.pressure"),
                    oom=memory["oom"], oom_kill=memory["oom_kill"])

    @contextmanager
    def hold(self):
        # One worker per physical budget, even if two lanes are misconfigured
        # in the same cgroup. PostgreSQL separately protects slot ownership.
        import fcntl

        try:
            descriptor = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY)
        except OSError as error:
            raise RunError("RESOURCE_UNAVAILABLE", ISOLATED_ERROR) from error
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise RunError("RESOURCE_UNAVAILABLE", "El cgroup ya tiene un worker inscrito.") from error
            self.check(admission=True)
            yield
        finally:
            os.close(descriptor)
