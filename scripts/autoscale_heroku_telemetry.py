"""Convert official Heroku router/runtime log fields to private, bounded metric snapshots."""
import argparse
from collections import deque
from datetime import datetime
import json
from math import ceil
from pathlib import Path
import re
import sys
from threading import Event, Lock, Thread
from time import time


STAGING_HOST = "newglass-api-staging-5f52e8e9b00c.herokuapp.com"
SOURCE = re.compile(r"^(\S+) heroku\[(router|(?:web|worker)\.[1-9][0-9]?)\]: (.*)$")
RUNTIME = re.compile(r"\bsource=((?:web|worker)\.[1-9][0-9]?)\b")


class Telemetry:
    def __init__(self):
        self.requests = deque(maxlen=20000)
        self.runtime = {}
        self.started = set()
        self.lock = Lock()

    def accept(self, line):
        message = SOURCE.match(line)
        if not message:
            return
        stamp, source, body = message.groups()
        try:
            at = datetime.fromisoformat(stamp).timestamp()
        except ValueError:
            return
        with self.lock:
            if source == "router":
                self._request(at, body)
            else:
                self._runtime(at, source, body)

    def _request(self, at, body):
        host = re.search(r"\bhost=(\S+)", body)
        code = re.search(r"\bstatus=(\d{3})\b", body)
        service = re.search(r"\bservice=(\d+)ms\b", body)
        connect = re.search(r"\bconnect=(\d+)ms\b", body)
        if host and host[1] == STAGING_HOST and code:
            elapsed = int(service[1]) + int(connect[1] if connect else 0) if service else None
            self.requests.append((at, int(code[1]), elapsed))

    def _runtime(self, at, source, body):
        reported = RUNTIME.search(body)
        if reported:
            source = reported[1]
        axis, lane = source.split(".")
        key = (axis, int(lane))
        record = self.runtime.setdefault(key, dict(axis=axis, lane=int(lane), r14=0, r15=0, restarts=0))
        memory = re.search(r"\bsample#memory_rss=(\d+(?:\.\d+)?)MB\b", body)
        load = re.search(r"\bsample#load_avg_1m=(\d+(?:\.\d+)?)\b", body)
        if memory:
            record["rss_bytes"] = round(float(memory[1])*1024*1024)
            record["rss_at"] = at
        if load:
            record["load_1m"] = float(load[1])
            record["load_at"] = at
        error = re.search(r"\bError R(14|15)\b", body)
        if error:
            record["r" + error[1]] += 1
        if body.startswith("Starting process with command"):
            if key in self.started:
                record["restarts"] += 1
            self.started.add(key)

    def latest(self, now):
        with self.lock:
            rows = [(status, elapsed) for at, status, elapsed in self.requests if now - 10 <= at <= now + 2]
            runtime = [item.copy() for item in self.runtime.values()]
        for dyno in runtime:
            for metric, timestamp in (("rss_bytes", "rss_at"), ("load_1m", "load_at")):
                if now - dyno.pop(timestamp, 0) > 120:
                    dyno.pop(metric, None)
        durations = sorted(elapsed for _, elapsed in rows if elapsed is not None)
        if not durations:
            return None, runtime
        return dict(captured_at=now, samples=len(durations), rps=len(rows)/10,
                    p95_ms=durations[ceil(.95*len(durations))-1],
                    error_ratio=sum(code >= 500 for code, _ in rows)/len(rows)), runtime


def save(path, value):
    temporary = path.with_suffix(path.suffix + ".partial")
    temporary.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--http-samples", type=Path, required=True)
    parser.add_argument("--dyno-metrics", type=Path, required=True)
    args = parser.parse_args()
    collector, done = Telemetry(), Event()

    def read():
        try:
            for line in sys.stdin:
                collector.accept(line)
        finally:
            done.set()

    Thread(target=read, daemon=True).start()
    while True:
        web, runtime = collector.latest(time())
        save(args.http_samples, web)
        save(args.dyno_metrics, runtime)
        if done.wait(2):
            break


if __name__ == "__main__":
    main()
