"""Export measured autoscaler and Locust samples to Prometheus or a real comparative figure."""
import argparse
import csv
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from math import ceil, isfinite
from statistics import median
import os
from pathlib import Path


def history(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def metrics(timeline, summary):
    rows = history(timeline)
    if not rows:
        return ""
    completed = json.loads(summary.read_text(encoding="utf-8"))["jobs"] if summary.exists() else []
    return format_samples(rows, completed)


def format_samples(rows, completed=()):
    latest = rows[-1]
    samples = []

    def add(name, value, labels=""):
        if isinstance(value, (int, float)) and isfinite(value):
            samples.append(f"newglass_{name}{labels} {value}")

    for axis in ("web", "worker"):
        label = f'{{process="{axis}"}}'
        add("dynos", latest["running"][axis], label)
        add("dynos_desired", latest["desired"][axis], label)
        for direction, delta in (("up", 1), ("down", -1)):
            count = sum(row.get("event") is not None and row["event"]["kind"] == "applied"
                and row["event"]["axis"] == axis
                and (row["event"]["target"][axis] - row["event"]["before"][axis]) == delta for row in rows)
            add("scale_events_total", count, f'{{process="{axis}",direction="{direction}"}}')
    for field, name in (("waiting", "jobs_waiting"), ("running", "jobs_running"), ("blocked", "jobs_blocked"),
                        ("oldest_seconds", "oldest_wait_seconds"), ("open_connections", "database_connections"),
                        ("mean_runtime_seconds", "job_execution_seconds_mean")):
        add(name, latest["queue"][field])
    if latest.get("load"):
        load = latest["load"]
        for field, name in (("users", "locust_users"), ("rps", "locust_http_rps"), ("total_errors", "locust_http_errors_10s"),
                            ("error_ratio", "locust_server_errors_ratio")):
            add(name, load.get(field))
        for role in ("operario", "almacenero"):
            for quantile in ("0.5", "0.95", "0.99"):
                value = load.get("roles", {}).get(role, {}).get(quantile)
                add("locust_http_milliseconds", value, f'{{role="{role}",quantile="{quantile}"}}')
    previous = rows[-2] if len(rows) >= 2 else None
    for dyno in latest.get("dynos", []):
        if dyno["axis"] not in ("web", "worker") or type(dyno["lane"]) is not int:
            continue
        label = f'{{process="{dyno["axis"]}",instance="{dyno["lane"]}"}}'
        add("dyno_rss_bytes", dyno.get("rss_bytes"), label)
        if "r14" in dyno:
            add("dyno_r14_total", dyno["r14"], label)
        if "r15" in dyno:
            add("dyno_r15_total", dyno["r15"], label)
        if "restarts" in dyno:
            add("dyno_restarts_total", dyno["restarts"], label)
        if previous is not None and "cpu_ticks" in dyno:
            old = next((entry for entry in previous.get("dynos", [])
                        if (entry["axis"], entry["lane"], entry.get("pid")) ==
                        (dyno["axis"], dyno["lane"], dyno.get("pid"))), None)
            if old and latest["at"] > previous["at"] and dyno["cpu_ticks"] >= old["cpu_ticks"]:
                ratio = (dyno["cpu_ticks"] - old["cpu_ticks"]) / os.sysconf("SC_CLK_TCK") / (latest["at"] - previous["at"])
                add("dyno_cpu_cores", ratio, label)
        elif "load_1m" in dyno:
            add("dyno_load_1m", dyno["load_1m"], label)
    if completed:
        for index, phase in enumerate(("wait", "execution", "total"), 1):
            items = sorted(row[index] for row in completed)
            add("job_seconds_p95", items[ceil(.95 * len(items)) - 1], f'{{phase="{phase}"}}')
        add("jobs_completed_measured", len(completed))
    return "\n".join(samples) + "\n"


def replay(folder, mode, output):
    rows = history(folder / (mode + "-timeline.jsonl"))
    if not rows:
        raise ValueError("Missing measured timeline")
    completed = json.loads((folder / (mode + "-summary.json")).read_text(encoding="utf-8"))["jobs"]
    with output.open("w", encoding="utf-8") as handle:
        for index, row in enumerate(rows, start=1):
            values = completed if index == len(rows) else ()
            for line in format_samples(rows[:index], values).splitlines():
                metric, value = line.rsplit(" ", 1)
                label = f'experiment="{mode}"'
                labeled = metric[:-1] + "," + label + "}" if metric.endswith("}") else metric + "{" + label + "}"
                handle.write(f"{labeled} {value} {row['at']:.3f}\n")
        handle.write("# EOF\n")


def serve(port, timeline, summary):
    class Exporter(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return
            try:
                result = metrics(timeline, summary).encode()
            except (OSError, ValueError, KeyError):
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.end_headers()
            self.wfile.write(result)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Exporter) as server:
        server.serve_forever()


def chart(folder, destination):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    figure, grid = plt.subplots(3, 2, figsize=(12, 8), sharex="col", sharey="row", layout="constrained")
    for column, mode in enumerate(("fixed", "adaptive")):
        rows = history(folder / (mode + "-timeline.jsonl"))
        if not rows:
            raise ValueError(f"Missing measured timeline for {mode}")
        clock = [row["at"] - rows[0]["at"] for row in rows]
        top, middle, bottom = grid[:, column]
        top.set_title("Capacidad fija" if mode == "fixed" else "Autoscaling local")
        for axis, style in (("worker", "-"), ("web", "--")):
            top.step(clock, [row["running"][axis] for row in rows], where="post", label=axis, linestyle=style)
        top.yaxis.set_major_locator(MaxNLocator(integer=True))
        middle.yaxis.set_major_locator(MaxNLocator(integer=True))
        middle.step(clock, [row["load"]["users"] if row.get("load") else None for row in rows],
                    where="post", label="usuarios Locust")
        for name, label in (("waiting", "en cola"), ("running", "comparaciones activas")):
            middle.step(clock, [row["queue"][name] for row in rows], where="post", label=label)
        for role in ("operario", "almacenero"):
            bottom.plot(clock, [row["load"]["roles"].get(role, {}).get("0.95") if row.get("load") else None
                                for row in rows], label=role)
        for at, row in zip(clock, rows):
            event = row.get("event")
            if event and event["kind"] == "applied":
                for panel in (top, middle, bottom):
                    panel.axvline(at, color="#555555", linestyle=":", alpha=.5, linewidth=1)
        for panel in (top, middle, bottom):
            panel.legend(loc="best", fontsize=8)
            panel.grid(alpha=.2)
        bottom.set_xlabel("Segundos desde el inicio de la medición")
    for row, label in enumerate(("Procesos reales", "Usuarios y trabajos", "p95 HTTP (ms)")):
        grid[row, 0].set_ylabel(label)
    figure.suptitle("NewGlass · Locust + PostgreSQL 17 + Uvicorn en WSL2")
    figure.savefig(destination, dpi=160)


def compare(folder):
    results = {}
    for mode in ("fixed", "adaptive"):
        report = json.loads((folder / (mode + "-summary.json")).read_text(encoding="utf-8"))
        rows = history(folder / (mode + "-timeline.jsonl"))
        with (folder / (mode + "-locust.csv")).open(newline="", encoding="utf-8") as handle:
            requests = list(csv.DictReader(handle))
        timestamps = [float(row["time"]) for row in requests]
        span = max(timestamps) - min(timestamps)
        roles = {}
        for name in ("operario", "almacenero"):
            data = [row for row in requests if row["role"] == name]
            latencies = sorted(float(row["duration_ms"]) for row in data)
            roles[name] = dict(
                samples=len(data), failed=sum(row["failed"] == "1" for row in data),
                rps=len(data) / span,
                web_processes=sorted({row["web_instance"] for row in data if row["web_instance"]}),
                **{f"p{int(q*100)}_ms": latencies[ceil(q*len(latencies))-1] for q in (.50, .95, .99)})
        results[mode] = dict(
            roles=roles, rps=len(requests) / span, users=max((row.get("load") or {}).get("users", 0) for row in rows),
            http_statuses={code: sum(row["status"] == code for row in requests) for code in
                           sorted({row["status"] for row in requests})},
            jobs=len(report["jobs"]), maximum_running=report["maximum_running"],
            peak_connections=report["peak_connections"], no_movements=report["no_movements"],
            final_formation=rows[-1]["running"], events=[
                [event["axis"], event["before"][event["axis"]], event["target"][event["axis"]]]
                for event in report["events"]],
            peak_rss_mib=max(sum(dyno["rss_bytes"] for dyno in row.get("dynos", [])) for row in rows)/2**20,
            job_medians_seconds={name: median(job[idx] for job in report["jobs"])
                                 for idx, name in enumerate(("wait", "execution", "total"), 1)})
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("chart", "serve", "compare", "replay"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--run", choices=("fixed", "adaptive"), default="adaptive")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--port", type=int, default=9167)
    args = parser.parse_args()
    if args.mode == "chart":
        chart(args.folder, args.output or args.folder / "fixed-vs-adaptive.png")
    elif args.mode == "compare":
        result = json.dumps(compare(args.folder), indent=2)
        if args.output:
            args.output.write_text(result + "\n", encoding="utf-8")
        else:
            print(result)
    elif args.mode == "replay":
        replay(args.folder, args.run, args.output or args.folder / (args.run + ".openmetrics"))
    else:
        serve(args.port, args.folder / (args.run + "-timeline.jsonl"), args.folder / (args.run + "-summary.json"))


if __name__ == "__main__":
    main()
