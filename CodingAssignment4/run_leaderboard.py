"""One command for the leaderboard: start 3 fresh stores, tune the client to this machine, run the full
benchmark, stop the stores.

    python3 run_leaderboard.py                                # recommended
    python3 run_leaderboard.py --processes 5 --concurrency 8  # fixed settings, no tuning
    python3 run_leaderboard.py --ops 1000000                  # longer run (any benchmark.py option works)
"""
import sys

if sys.version_info < (3, 8):
    sys.exit("Python 3.8 or newer is needed (this is Python %d.%d)." % sys.version_info[:2])

import argparse
import os
import socket
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from benchmark import default_processes, usable_cpus  # noqa: E402
from cluster import DEFAULT_PORTS, PID_FILE, port_free  # noqa: E402
from tune import auto_tune  # noqa: E402

python = sys.executable


def pick_ports():
    if all(port_free(p) for p in DEFAULT_PORTS):
        return DEFAULT_PORTS
    ports = []
    socks = []
    for _ in range(3):                            # let the OS pick 3 free ports
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        socks.append(s)
        ports.append(s.getsockname()[1])
    for s in socks:
        s.close()
    busy = [p for p in DEFAULT_PORTS if not port_free(p)]
    print(f"Port(s) {busy} are busy on this machine; the stores use ports {ports} instead.", flush=True)
    return ports


def cluster(*args):
    return subprocess.run([python, os.path.join(HERE, "cluster.py"), *args]).returncode


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--no-tune", action="store_true", help="skip tuning; use --processes/--concurrency or defaults")
    p.add_argument("--processes", type=int, default=0)
    p.add_argument("--concurrency", type=int, default=0)
    p.add_argument("--python", action="store_true", help="run the Python stores instead of kvnode")
    p.add_argument("--full-features", action="store_true",
                   help="keep the access log and write every PUT to disk at once (slower)")
    known, rest = p.parse_known_args()
    if any(a == "--urls" or a.startswith("--urls=") for a in rest):
        sys.exit("run_leaderboard.py starts its own stores; for other machines use benchmark.py --urls")

    if os.path.exists(PID_FILE):
        print("Stopping a cluster left over from an earlier run...", flush=True)
        cluster("stop")
    ports = pick_ports()
    urls = ",".join(f"http://127.0.0.1:{port}" for port in ports)
    start = ["start", "--fresh", "--ports", ",".join(map(str, ports))]
    start += ["--python"] if known.python else []
    start += ["--full-features"] if known.full_features else []
    if cluster(*start) != 0:
        sys.exit("Could not start the stores; see the message above.")

    code = 1
    try:
        procs, conc = known.processes, known.concurrency
        if not known.no_tune and not (procs or conc):
            print(f"\nTuning the client to this machine ({usable_cpus()} CPU cores)...", flush=True)
            try:
                best, _ = auto_tune(extra=["--urls", urls])
                procs, conc = best["processes"], best["concurrency"]
            except RuntimeError as e:
                print(f"Tuning failed ({e}); using the default settings.", flush=True)
        procs, conc = procs or default_processes(), conc or 8
        print(f"\nChosen: --processes {procs} --concurrency {conc}\n", flush=True)
        code = subprocess.run([python, os.path.join(HERE, "benchmark.py"), "--label", "leaderboard",
                               "--urls", urls, "--processes", str(procs), "--concurrency", str(conc),
                               *rest]).returncode
    except KeyboardInterrupt:
        print("\nInterrupted.", flush=True)
        code = 130
    finally:
        cluster("stop")
    sys.exit(code)


if __name__ == "__main__":
    main()
