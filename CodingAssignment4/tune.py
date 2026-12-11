import argparse
import csv
import os
import re
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LINE = re.compile(r"THROUGHPUT ([\d.]+) requests/s \| AVERAGE LATENCY ([\d.na]+) ms \| ERROR RATE ([\d.]+) %")


def default_grid():
    cores = os.cpu_count() or 2
    procs = sorted({max(1, cores // 3), max(1, cores // 2), max(1, round(cores * 2 / 3)), cores})
    return procs, [8, 16, 32]


def run_once(procs, conc, ops, extra=()):
    out = subprocess.run([sys.executable, os.path.join(HERE, "benchmark.py"), "--quiet",
                          "--ops", str(ops), "--processes", str(procs), "--concurrency", str(conc),
                          "--phases", "set,get", "--warmup", "500",
                          "--out-dir", os.path.join(HERE, "results", "tuning_runs"), *extra],
                         capture_output=True, text=True)
    m = LINE.search(out.stdout)
    if not m:
        raise RuntimeError(f"benchmark failed:\n{out.stdout}\n{out.stderr}")
    return float(m.group(1)), float(m.group(2)), float(m.group(3))


def sweep(procs_list, conc_list, ops, repeats=1, extra=(), show=True):
    table = []
    if show:
        print(f"{'procs':>6}{'conc':>6}{'ops/s':>11}{'avg ms':>9}{'err %':>7}")
    for procs in procs_list:
        for conc in conc_list:
            runs = []
            for _ in range(repeats):
                try:
                    runs.append(run_once(procs, conc, ops, extra))
                except RuntimeError as e:
                    if show:
                        print(f"{procs:>6}{conc:>6}  skipped: {str(e).strip().splitlines()[-1][:60]}", flush=True)
                    time.sleep(5)
            if not runs:
                continue
            row = {"processes": procs, "concurrency": conc,
                   "throughput_ops_s": statistics.median(r[0] for r in runs),
                   "avg_ms": statistics.median(r[1] for r in runs),
                   "error_rate_pct": max(r[2] for r in runs)}
            table.append(row)
            if show:
                print(f"{procs:>6}{conc:>6}{row['throughput_ops_s']:>11.0f}{row['avg_ms']:>9.3f}"
                      f"{row['error_rate_pct']:>7}", flush=True)
    return table


def pick_best(table, tolerance=0.03):
    if not table:
        raise SystemExit("Every tuning trial failed; see the messages above.")
    top = max(r["throughput_ops_s"] for r in table)
    close = [r for r in table if r["throughput_ops_s"] >= (1 - tolerance) * top]
    return min(close, key=lambda r: r["avg_ms"])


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
    best = pick_best(table)
    fastest = max(table, key=lambda r: r["throughput_ops_s"])
    print(f"\nHighest throughput: --processes {fastest['processes']} --concurrency {fastest['concurrency']} "
          f"({fastest['throughput_ops_s']:.0f} ops/s, {fastest['avg_ms']:.3f} ms)")
    print(f"Recommended:        --processes {best['processes']} --concurrency {best['concurrency']} "
          f"({best['throughput_ops_s']:.0f} ops/s, {best['avg_ms']:.3f} ms)")
    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    with open(os.path.join(HERE, "results", "tuning.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(table[0]))
        w.writeheader()
        w.writerows(table)


if __name__ == "__main__":
    main()