"""Headless, bounded load profiles. Credentials and disposable resources are supplied outside Git."""
from collections import deque
import csv
import json
from math import ceil
import os
from pathlib import Path
from queue import Empty, Queue
from time import time
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

import gevent
from locust import HttpUser, LoadTestShape, constant, events, task
from locust.exception import StopUser


STAGING = "newglass-api-staging-5f52e8e9b00c.herokuapp.com"
V2 = "/api/optimization/comparisons-v2"
INVENTORY = "/api/inventory/planchas"
PEOPLE = {role: Queue() for role in ("operario", "almacenero")}
REQUESTS = deque(maxlen=20000)
RUN = os.environ.get("NG_LOAD_RUN", "lab")
WRITER = None
HANDLE = None
REPORT = None
EXPORTER = None


def percentile(values, fraction):
    return sorted(values)[max(0, ceil(len(values) * fraction) - 1)] if values else 0


def api_target(host, allow_remote):
    url = urlsplit(host or "")
    if url.username or url.password or url.query or url.fragment or url.path not in ("", "/"):
        raise ValueError("Unexpected load-test URL")
    if url.scheme == "http" and url.hostname == "127.0.0.1":
        return
    if allow_remote and url.scheme == "https" and url.hostname == STAGING and url.port in (None, 443):
        return
    raise ValueError("Target is not the authorized isolated QA API")


@events.test_start.add_listener
def begin(environment, **_):
    global HANDLE, REPORT, WRITER, EXPORTER
    api_target(environment.host, os.getenv("NG_STAGING_LOAD_APPROVAL") == "authorized-staging-load")
    fixtures = Path(os.environ["NG_LOAD_FIXTURES"])
    if fixtures.stat().st_mode & 0o077:
        raise ValueError("Load credentials must be in a private file")
    spec = json.loads(fixtures.read_text(encoding="utf-8"))
    if spec["target"] != environment.host or spec["disposable"] is not True:
        raise ValueError("Fixture is not marked for this disposable target")
    for item in spec["users"]:
        PEOPLE[item["role"]].put(item)
    REPORT = Path(os.environ["NG_LOAD_TELEMETRY"])
    HANDLE = REPORT.with_suffix(".csv").open("w", newline="", encoding="utf-8")
    WRITER = csv.writer(HANDLE)
    WRITER.writerow(["time", "role", "endpoint", "method", "duration_ms", "status", "failed", "web_instance", "error_type"])
    EXPORTER = gevent.spawn(publish, environment)


@events.test_stop.add_listener
def end(environment, **_):
    if EXPORTER is not None:
        EXPORTER.kill()
        export(environment)
    if HANDLE is not None:
        HANDLE.close()


@events.request.add_listener
def record(request_type, name, response_time, response, context, exception, **_):
    now = time()
    role = context.get("role", "unknown")
    code = getattr(response, "status_code", 0)
    failed = exception is not None
    REQUESTS.append((now, role, response_time, code, failed))
    if WRITER is not None:
        web = (getattr(response, "headers", None) or {}).get("X-NewGlass-Lab-Web", "")
        underlying = getattr(response, "error", None)
        error_type = type(underlying if underlying is not None else exception).__name__ if failed else ""
        WRITER.writerow([now, role, name, request_type, response_time, code, int(failed), web, error_type])


def export(environment):
    now = time()
    recent = [row for row in REQUESTS if row[0] >= now - 10]
    samples = len(recent)
    ratios = sum(row[3] >= 500 or row[3] == 0 for row in recent) / max(1, samples)
    durations = [row[2] for row in recent]
    roles = {role: {str(q): percentile([row[2] for row in recent if row[1] == role], q) for q in (.50, .95, .99)}
             for role in PEOPLE if any(row[1] == role for row in recent)}
    users = environment.runner.user_count
    environment.ng_peak_users = max(users, getattr(environment, "ng_peak_users", 0))
    result = dict(captured_at=now, samples=samples, rps=samples / 10, p95_ms=percentile(durations, .95),
                  error_ratio=ratios, total_errors=sum(row[4] for row in recent),
                  roles=roles, users=users, peak_users=environment.ng_peak_users,
                  stop_reason=getattr(environment, "ng_stop", None))
    target = REPORT.with_suffix(".partial")
    target.write_text(json.dumps(result), encoding="utf-8")
    target.replace(REPORT)
    if HANDLE is not None:
        HANDLE.flush()
    return result


def publish(environment):
    threshold = float(os.getenv("NG_LOAD_MAX_SERVER_ERROR_RATIO", "0.20"))
    latency_limit = float(os.getenv("NG_LOAD_MAX_P95_MS", "0"))
    if not 0 < threshold <= .20 or latency_limit < 0:
        raise ValueError("Unsupported saturation threshold")
    excess_latency = 0
    while True:
        values = export(environment)
        behind = latency_limit and values["samples"] >= 50 and values["p95_ms"] >= latency_limit
        excess_latency = excess_latency + 1 if behind else 0
        if values["samples"] >= 20 and values["error_ratio"] >= threshold:
            environment.ng_stop = "http_5xx_or_transport_saturation"
        elif excess_latency >= 3:
            environment.ng_stop = "latency_saturation"
        if getattr(environment, "ng_stop", None):
            environment.process_exit_code = 1
            gevent.spawn(environment.runner.quit)
            return
        gevent.sleep(1)


class RampAndDrain(LoadTestShape):
    def tick(self):
        stages = [int(value) for value in os.getenv("NG_LOAD_STEPS", "2,5,10,20,50,100").split(",")]
        duration = int(os.getenv("NG_LOAD_STAGE_SECONDS", "45"))
        if not stages or any(value < 1 or value > 100 for value in stages) or duration < 3:
            raise ValueError("Unsupported Locust levels")
        elapsed = self.get_run_time()
        stage = int(elapsed // duration)
        if stage < len(stages):
            return stages[stage], min(stages[stage], int(os.getenv("NG_LOAD_SPAWN_RATE", "5")))
        if elapsed < len(stages) * duration + int(os.getenv("NG_LOAD_DRAIN_SECONDS", "90")):
            return 0, 5
        return None


class SessionUser(HttpUser):
    abstract = True
    wait_time = constant(1)

    def context(self):
        return {"role": self.role}

    def on_start(self):
        try:
            self.fixture = PEOPLE[self.role].get_nowait()
        except Empty:
            self.environment.ng_stop = "insufficient_distinct_fixtures"
            self.environment.process_exit_code = 1
            gevent.spawn(self.environment.runner.quit)
            raise StopUser() from None
        with self.client.post("/api/auth/login", json=self.fixture["credentials"], timeout=7,
                              name="/api/auth/login", catch_response=True) as response:
            if response.status_code != 200:
                response.failure("QA login failed")
                self.environment.ng_stop = "qa_login_failed"
                self.environment.process_exit_code = 1
                gevent.spawn(self.environment.runner.quit)
                raise StopUser()
            self.client.headers["Authorization"] = "Bearer " + response.json()["access_token"]


class Operario(SessionUser):
    role = "operario"

    def on_start(self):
        super().on_start()
        self.orders = deque(self.fixture["orders"])
        self.job = None

    @task(4)
    def compare(self):
        if self.job is not None:
            with self.client.get(f"{V2}/{self.job}", timeout=7, catch_response=True,
                                 name=V2 + "/{id}") as response:
                if response.status_code != 200 or not response.json()["terminal"]:
                    return
                item = response.json()
            if not item["supervisor_stopped"]:
                self.environment.ng_stop = "unverified_worker_close"
                self.environment.process_exit_code = 1
                gevent.spawn(self.environment.runner.quit)
                return
            released = self.client.post(f"{V2}/{self.job}/release", json={"expected_version": item["version"]},
                                        timeout=7, name=V2 + "/{id}/release")
            if released.status_code != 200:
                return
            self.job = None
        if not self.orders:
            return
        order = self.orders[0]
        key = uuid5(NAMESPACE_URL, f"newglass:{RUN}:{order}").hex
        with self.client.post(V2, headers={"Idempotency-Key": key}, json={"order_ids": [order]},
                              timeout=7, catch_response=True) as response:
            if response.status_code in (200, 201):
                self.job = response.json()["comparison_id"]
                self.orders.popleft()
            elif response.status_code == 503 and response.json().get("detail", {}).get("request_accepted") is False:
                # A bounded queue can defer a request. Preserve its idempotency key across retries.
                response.success()

    @task
    def orders_list(self):
        self.client.get("/api/orders", name="/api/orders", timeout=7)


class Almacenero(SessionUser):
    role = "almacenero"

    def on_start(self):
        super().on_start()
        self.stock = self.fixture["stock_id"]
        self.quantity = self.fixture["quantity"]
        if "new_stock" in self.fixture:
            self.client.post(INVENTORY, json=self.fixture["new_stock"], timeout=7, name=INVENTORY)

    @task(3)
    def read_inventory(self):
        self.client.get(INVENTORY, timeout=7)

    @task
    def qa_update(self):
        quantity = self.quantity + 1 if self.quantity == self.fixture["quantity"] else self.quantity - 1
        response = self.client.patch(f"{INVENTORY}/{self.stock}", json={"cantidad": quantity}, timeout=7,
                                     name=INVENTORY + "/{id}")
        if response.status_code == 200:
            self.quantity = quantity
        self.client.get(f"{INVENTORY}/{self.stock}/movimientos", timeout=7,
                        name=INVENTORY + "/{id}/movimientos")
