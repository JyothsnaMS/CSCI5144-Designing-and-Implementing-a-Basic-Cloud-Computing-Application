import argparse
import os
import subprocess
import sys

from tune import default_grid, pick_best, sweep

HERE = os.path.dirname(os.path.abspath(__file__))
python = sys.executable


def main():
    p = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--no-tune", action="store_true", help="skip the quick tuning sweep")
    p.add_argument("--processes", type=int, default=0)
    p.add_argument("--concurrency", type=int, default=0)
    p.add_argument("--python", action="store_true", help="run the Python stores instead of kvnode")
    p.add_argument("--full-features", action="store_true",
                   help="keep the access log and write every PUT to disk at once (slower)")
    known, rest = p.parse_known_args()

    cluster_args = ["--python"] if known.python else []
    if not known.full_features:
        cluster_args.append("--fast")
    subprocess.run([python, os.path.join(HERE, "cluster.py"), "start", "--fresh", *cluster_args], check=True)
    try:
        procs, conc = known.processes, known.concurrency
        if not known.no_tune and not (procs and conc):
            grid_p, grid_c = default_grid()
            print(f"\nQuick tuning on {os.cpu_count()} CPU cores (set+get, 60000 keys per trial)...")
            best = pick_best(sweep([procs] if procs else grid_p, [conc] if conc else grid_c, 60000))
            procs, conc = best["processes"], best["concurrency"]
            print(f"Chosen: --processes {procs} --concurrency {conc}")
        settings = []
        if procs:
            settings += ["--processes", str(procs)]
        if conc:
            settings += ["--concurrency", str(conc)]
        code = subprocess.run([python, os.path.join(HERE, "benchmark.py"), "--label", "leaderboard",
                               *settings, *rest]).returncode
    finally:
        subprocess.run([python, os.path.join(HERE, "cluster.py"), "stop"])
    sys.exit(code)


if __name__ == "__main__":
    main()