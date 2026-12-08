"""Stepped JMeter load test of Maharych's own infrastructure (Nginx -> Go API -> PostgreSQL).

Gemini is an external shared service, so no request here reaches it. JMeter runs in Docker
(no local Java needed) inside the Compose network and calls Nginx directly. For every load
level the script produces a JMeter HTML dashboard, samples ``docker stats`` and finally writes
``results/summary.md`` with one table for the explanatory note.

The stack must run WITHOUT SMTP, otherwise every registration sends a real email:

    SMTP_HOST= SMTP_USER= SMTP_PASSWORD= docker compose up -d     (bash)
    python tests/load/run_load.py --levels 10 25 50 100 --duration 180

Results go to tests/load/results/ (ignored by git).
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
IMAGE = "justb4/jmeter:5.5"
WATCHED = ("nginx", "backend", "db", "voice_ai")


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True, capture_output=True, **kw).stdout.strip()


def compose_container(service):
    cid = run(["docker", "compose", "ps", "-q", service], cwd=HERE.parents[1])
    if not cid:
        sys.exit(f"service '{service}' is not running: start the stack first")
    return cid


def smtp_disabled(backend_cid):
    env = run(["docker", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", backend_cid])
    values = dict(line.split("=", 1) for line in env.splitlines() if "=" in line)
    return not values.get("SMTP_HOST") or not values.get("SMTP_USER") or not values.get("SMTP_PASSWORD")


class StatsSampler(threading.Thread):
    """Samples CPU % and memory of the watched containers every few seconds."""

    def __init__(self, names):
        super().__init__(daemon=True)
        self.names = names
        self.samples = {name: [] for name in names.values()}
        self.stop = threading.Event()

    def run(self):
        fmt = "{{.ID}};{{.CPUPerc}};{{.MemUsage}}"
        while not self.stop.is_set():
            try:
                out = run(["docker", "stats", "--no-stream", "--format", fmt, *self.names])
            except subprocess.CalledProcessError:
                continue
            for line in out.splitlines():
                cid, cpu, mem = line.split(";")
                name = next((n for c, n in self.names.items() if c.startswith(cid)), None)
                if name:
                    self.samples[name].append((float(cpu.rstrip("%")), mem.split("/")[0].strip()))
            self.stop.wait(2)

    def summary(self):
        result = {}
        for name, rows in self.samples.items():
            cpus = [cpu for cpu, _ in rows]
            result[name] = {
                "cpu_avg": sum(cpus) / len(cpus) if cpus else 0.0,
                "cpu_max": max(cpus) if cpus else 0.0,
                "mem_last": rows[-1][1] if rows else "-",
            }
        return result


def run_level(level, args, network):
    out = RESULTS / f"u{level:03d}"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    cids = {compose_container(s): s for s in WATCHED}
    sampler = StatsSampler(cids)
    sampler.start()
    cmd = [
        "docker", "run", "--rm", "--network", network,
        "-v", f"{HERE}:/load",
        IMAGE, "-n", "-t", "/load/rest_api.jmx",
        "-Jhost=nginx", "-Jport=80",
        f"-Jusers={level}", f"-Jreaders={level}",
        f"-Jrampup={args.rampup}", f"-Jduration={args.duration}",
        "-Jjmeter.reportgenerator.overall_granularity=5000",
        # One-off per-thread setup (registration, profile) is excluded from the steady-state report.
        # No spaces: the image's entrypoint re-splits arguments on whitespace.
        "-Jjmeter.reportgenerator.sample_filter=^(0[1-9]|R[0-9]).*",
        "-l", f"/load/results/u{level:03d}/results.jtl",
        "-j", f"/load/results/u{level:03d}/jmeter.log",
        "-e", "-o", f"/load/results/u{level:03d}/report",
    ]
    print(f"level {level}+{level} threads, {args.duration}s ...", flush=True)
    started = time.time()
    subprocess.run(cmd, check=True)
    sampler.stop.set()
    sampler.join()
    stats = json.loads((out / "report" / "statistics.json").read_text(encoding="utf-8"))
    resources = sampler.summary()
    (out / "resources.json").write_text(json.dumps(resources, indent=2), encoding="utf-8")
    print(f"  done in {time.time() - started:.0f}s: total {stats['Total']['throughput']:.1f} req/s, "
          f"errors {stats['Total']['errorPct']:.2f}%", flush=True)
    return stats, resources


def fmt(value, digits=0):
    text = f"{value:.{digits}f}"
    return text.replace(".", ",")


def write_summary(levels, outcomes, args):
    lines = [
        f"# JMeter load test summary",
        "",
        f"Users + readers per level, ramp-up {args.rampup} s, duration {args.duration} s, think time 0,5–1,5 s.",
        "",
        "## Overall",
        "",
        "| Потоки | Запитів | Запит/с | Медіана, мс | 90-й, мс | 95-й, мс | 99-й, мс | Помилки, % | CPU backend сер./макс., % | CPU db сер./макс., % | CPU nginx сер., % |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for level, (stats, res) in zip(levels, outcomes):
        t = stats["Total"]
        b, d, n = res["backend"], res["db"], res["nginx"]
        lines.append(
            f"| {level * 2} | {t['sampleCount']} | {fmt(t['throughput'], 1)} | {fmt(t['medianResTime'])} | "
            f"{fmt(t['pct1ResTime'])} | {fmt(t['pct2ResTime'])} | {fmt(t['pct3ResTime'])} | {fmt(t['errorPct'], 2)} | "
            f"{fmt(b['cpu_avg'])}/{fmt(b['cpu_max'])} | {fmt(d['cpu_avg'])}/{fmt(d['cpu_max'])} | {fmt(n['cpu_avg'])} |"
        )
    for level, (stats, _) in zip(levels, outcomes):
        lines += ["", f"## {level * 2} threads by request", "",
                  "| Запит | Кількість | Запит/с | Медіана, мс | 95-й, мс | Макс., мс | Помилки, % |",
                  "|---|---|---|---|---|---|---|"]
        for label in sorted(k for k in stats if k != "Total"):
            s = stats[label]
            lines.append(f"| {label} | {s['sampleCount']} | {fmt(s['throughput'], 1)} | {fmt(s['medianResTime'])} | "
                         f"{fmt(s['pct2ResTime'])} | {fmt(s['maxResTime'])} | {fmt(s['errorPct'], 2)} |")
    (RESULTS / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--levels", type=int, nargs="+", default=[10, 25, 50, 100],
                        help="threads per thread group (users and readers each)")
    parser.add_argument("--duration", type=int, default=180)
    parser.add_argument("--rampup", type=int, default=30)
    args = parser.parse_args()

    backend = compose_container("backend")
    if not smtp_disabled(backend):
        sys.exit("backend has SMTP configured: registrations would send real emails. "
                 "Restart it with empty SMTP_HOST/SMTP_USER/SMTP_PASSWORD (see module docstring).")
    nginx = compose_container("nginx")
    network = run(["docker", "inspect", "-f",
                   "{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}", nginx]).split()[0]

    RESULTS.mkdir(exist_ok=True)
    outcomes = [run_level(level, args, network) for level in args.levels]
    write_summary(args.levels, outcomes, args)
    print(f"summary: {RESULTS / 'summary.md'}")


if __name__ == "__main__":
    main()
