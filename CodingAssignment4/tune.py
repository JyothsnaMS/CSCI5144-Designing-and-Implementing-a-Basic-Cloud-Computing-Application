"""Find the client settings (--processes, --concurrency) that give the highest throughput on this machine.

Needs a running cluster (python3 cluster.py start). Usage:
    python3 tune.py                 # sweep, then print the recommended settings
    python3 tune.py --urls http://A:8081,http://B:8082,http://C:8083
"""
import argparse
import csv
import os
import re
import signal
import statistics
import subprocess
import sys
import time

from benchmark import usable_cpus

HERE = os.path.dirname(os.path.abspath(__file__))
LINE = re.compile(r"THROUGHPUT ([\d.]+) requests/s \| AVERAGE LATENCY ([\d.na]+) ms \| ERROR RATE ([\d.]+) %")
TRIAL_PHASES = "set,get,mixed"     # same operations as the real run, so a trial predicts it
TRIAL_TIMEOUT = 300                # seconds; a stuck trial is skipped instead of hanging the run


def default_grid():
    cores = usable_cpus()
    procs = sorted({max(1, cores // 3), max(1, cores // 2), max(1, round(cores * 2 / 3)), cores})
    # 32 requests in flight per process never won a full-length run on any machine we tried.
    return procs, [8, 16]


def run_once(procs, conc, ops, extra=()):
    cmd = [sys.executable, os.path.join(HERE, "benchmark.py"), "--quiet",
           "--ops", str(ops), "--processes", str(procs), "--concurrency", str(conc),
           "--phases", TRIAL_PHASES, "--warmup", "500",
           "--out-dir", os.path.join(HERE, "results", "tuning_runs"), *extra]
    # Own process group, so a timed-out trial can be stopped together with its client processes.
    kw = {"start_new_session": True} if os.name == "posix" else {}
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)
    try:
        out, err = proc.communicate(timeout=TRIAL_TIMEOUT)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        proc.kill()
        proc.communicate()
        raise RuntimeError(f"trial took longer than {TRIAL_TIMEOUT} s")
    m = LINE.search(out)
    if not m:
        raise RuntimeError(f"benchmark failed:\n{out}\n{err}")
    return float(m.group(1)), float(m.group(2)), float(m.group(3))


def sweep(procs_list, conc_list, ops, repeats=1, extra=(), show=True, header=True):
    table = []
    if show and header:
        print(f"{'procs':>6}{'conc':>6}{'ops/s':>11}{'avg ms':>9}{'err %':>7}", flush=True)
    for procs in procs_list:
        for conc in conc_list:
            runs = []
            for _ in range(repeats):
                try:
                    runs.append(run_once(procs, conc, ops, extra))
                except RuntimeError as e:
                    if show:
                        print(f"{procs:>6}{conc:>6}  skipped: {str(e).strip().splitlines()[-1][:60]}", flush=True)
                    time.sleep(2)
            if not runs:
                continue
            row = {"processes": procs, "concurrency": conc,
                   "throughput_ops_s": statistics.median(r[0] for r in runs),
                   "avg_ms": statistics.median(r[1] for r in runs),
                   "error_rate_pct": max(r[2] for r in runs),
                   "runs": [r[0] for r in runs]}
            table.append(row)
            if show:
                print(f"{procs:>6}{conc:>6}{row['throughput_ops_s']:>11.0f}{row['avg_ms']:>9.3f}"
                      f"{row['error_rate_pct']:>7}", flush=True)
    return table


def pick_best(table, tolerance=0.01):
    """Highest throughput (the leaderboard's main metric). Settings within 1% of the best are a tie,
    broken by the lower average latency."""
    if not table:
        raise RuntimeError("every tuning trial failed")
    top = max(r["throughput_ops_s"] for r in table)
    close = [r for r in table if r["throughput_ops_s"] >= (1 - tolerance) * top]
    return min(close, key=lambda r: r["avg_ms"])


def auto_tune(extra=(), quick_ops=60000, confirm_ops=100000, finalists=3, show=True):
    """Round 1: every setting once on a short run. Round 2: the fastest few twice more on a longer run.
    The winner has the highest median throughput over its 3 runs, so one lucky run cannot pick it."""
    procs, conc = default_grid()
    if show:
        print(f"Round 1: {len(procs) * len(conc)} settings, {quick_ops} keys per phase", flush=True)
    first = sweep(procs, conc, quick_ops, 1, extra, show)
    if not first:
        raise RuntimeError("every tuning trial failed")
    best = sorted(first, key=lambda r: -r["throughput_ops_s"])[:finalists]
    if show:
        print(f"Round 2: the fastest {len(best)} settings, twice more with {confirm_ops} keys per phase",
              flush=True)
    final = []
    for r in best:
        again = sweep([r["processes"]], [r["concurrency"]], confirm_ops, 2, extra, show, header=not final)
        runs = r["runs"] + (again[0]["runs"] if again else [])
        lat = [r["avg_ms"]] + ([again[0]["avg_ms"]] if again else [])
        final.append({**r, "throughput_ops_s": statistics.median(runs), "avg_ms": statistics.median(lat),
                      "runs": runs})
    if show:
        print("Median of all runs per setting (this decides):", flush=True)
        for r in sorted(final, key=lambda r: -r["throughput_ops_s"]):
            print(f"  --processes {r['processes']} --concurrency {r['concurrency']}: "
                  f"{r['throughput_ops_s']:.0f} ops/s over {len(r['runs'])} runs", flush=True)
    return pick_best(final), final


def main():
    procs, conc = default_grid()
    p = argparse.ArgumentParser()
    p.add_argument("--processes", default=",".join(map(str, procs)))
    p.add_argument("--concurrency", default=",".join(map(str, conc)))
    p.add_argument("--ops", type=int, default=100000, help="keys per phase in each trial")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--urls", default=None)
    a = p.parse_args()
    extra = ["--urls", a.urls] if a.urls else []

    table = sweep([int(x) for x in a.processes.split(",")], [int(x) for x in a.concurrency.split(",")],
                  a.ops, a.repeats, extra)
    try:
        best = pick_best(table)
    except RuntimeError as e:
        sys.exit(f"Tuning failed: {e}. Is the cluster running? (python3 cluster.py start)")
    print(f"\nRecommended: --processes {best['processes']} --concurrency {best['concurrency']} "
          f"({best['throughput_ops_s']:.0f} ops/s, {best['avg_ms']:.3f} ms)")
    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    with open(os.path.join(HERE, "results", "tuning.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["processes", "concurrency", "throughput_ops_s", "avg_ms",
                                          "error_rate_pct"], extrasaction="ignore")
        w.writeheader()
        w.writerows(table)


if __name__ == "__main__":
    main()
