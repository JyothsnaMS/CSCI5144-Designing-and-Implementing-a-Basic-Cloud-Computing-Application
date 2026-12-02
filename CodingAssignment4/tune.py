"""Try several client settings on THIS laptop and show which gives the best results.

The cluster must be running (python3 cluster.py start). Each setting is run REPEATS times and
the median is shown. Results also go to results/tuning.csv.

  python3 tune.py
  python3 tune.py --concurrency 4,8,16 --processes 1,2,3 --ops 30000 --repeats 3
"""
import argparse
import csv
import os
import statistics
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def run(conc, procs, ops):
    label = f"tune_c{conc}_p{procs}"
    subprocess.run([sys.executable, os.path.join(HERE, "benchmark.py"), "--ops", str(ops),
                    "--concurrency", str(conc), "--processes", str(procs), "--label", label,
                    "--out-dir", os.path.join(HERE, "results", "tuning_runs")],
                   check=True, stdout=subprocess.DEVNULL)
    with open(os.path.join(HERE, "results", "tuning_runs", "summary.csv")) as f:
        rows = [r for r in csv.DictReader(f) if r["label"] == label and r["phase"] == "OVERALL"]
    last = rows[-1]
    return float(last["throughput_ops_s"]), float(last["avg_ms"]), float(last["error_rate_pct"])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--concurrency", default="2,4,8,16,32")
    p.add_argument("--processes", default="1,2,3")
    p.add_argument("--ops", type=int, default=30000)
    p.add_argument("--repeats", type=int, default=3)
    a = p.parse_args()

    table = []
    print(f"{'procs':>6}{'conc':>6}{'ops/s':>11}{'avg ms':>9}{'err %':>7}")
    for procs in [int(x) for x in a.processes.split(",")]:
        for conc in [int(x) for x in a.concurrency.split(",")]:
            runs = [run(conc, procs, a.ops) for _ in range(a.repeats)]
            tput = statistics.median(r[0] for r in runs)
            lat = statistics.median(r[1] for r in runs)
            err = max(r[2] for r in runs)
            table.append({"processes": procs, "concurrency": conc, "throughput_ops_s": tput,
                          "avg_ms": lat, "error_rate_pct": err})
            print(f"{procs:>6}{conc:>6}{tput:>11.0f}{lat:>9.3f}{err:>7}")

    best_t = max(table, key=lambda r: r["throughput_ops_s"])
    best_l = min(table, key=lambda r: r["avg_ms"])
    print(f"\nHighest throughput: --processes {best_t['processes']} --concurrency {best_t['concurrency']} "
          f"({best_t['throughput_ops_s']:.0f} ops/s, {best_t['avg_ms']:.3f} ms)")
    print(f"Lowest latency:     --processes {best_l['processes']} --concurrency {best_l['concurrency']} "
          f"({best_l['throughput_ops_s']:.0f} ops/s, {best_l['avg_ms']:.3f} ms)")
    with open(os.path.join(HERE, "results", "tuning.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(table[0]))
        w.writeheader()
        w.writerows(table)


if __name__ == "__main__":
    main()
