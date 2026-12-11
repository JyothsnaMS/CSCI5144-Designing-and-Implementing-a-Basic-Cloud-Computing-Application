import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from urllib.request import urlopen

from build import find_kvnode

HERE = os.path.dirname(os.path.abspath(__file__))
PID_FILE = os.path.join(HERE, "cluster.pids")
NODES = [("store1", 8081), ("store2", 8082), ("store3", 8083)]


def is_up(port):
    try:
        with urlopen(f"http://127.0.0.1:{port}/", timeout=1) as r:
            return json.loads(r.read())
    except OSError:
        return None


def node_command(name, port, args):
    data_dir = os.path.join(HERE, "data", name)
    common = ["--host", args.host, "--port", str(port), "--data-dir", data_dir, "--node-id", name]
    kvnode = None if args.python else find_kvnode()
    if kvnode:
        extra = ["--cpus", str(args.cpus_per_node)] if args.cpus_per_node else []
        if args.fast:
            extra += ["--flush-ms", "50", "--snapshot-sec", "0"]
        else:
            if not args.no_access_log:
                extra += ["--access-log", os.path.join(HERE, "logs", f"{name}.access.log")]
            if args.flush_ms:
                extra += ["--flush-ms", str(args.flush_ms)]
        return [kvnode] + common + extra
    if not args.python:
        print("kvnode not available here; using the Python store (fast_server.py)")
    return [sys.executable, os.path.join(HERE, "fast_server.py")] + common


def selected(args):
    if not args.nodes:
        return NODES
    wanted = [n.strip() for n in args.nodes.split(",")]
    unknown = [n for n in wanted if n not in dict(NODES)]
    if unknown:
        sys.exit(f"Unknown node(s): {', '.join(unknown)}. Use store1, store2, store3.")
    return [(n, p) for n, p in NODES if n in wanted]


def start(args):
    fresh = args.fresh
    if os.path.exists(PID_FILE):
        sys.exit("Cluster already running (cluster.pids exists). Run: python3 cluster.py stop")
    if fresh:
        shutil.rmtree(os.path.join(HERE, "data"), ignore_errors=True)
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    pids = {}
    for name, port in selected(args):
        if is_up(port):
            sys.exit(f"Port {port} is already in use. Stop whatever is running there first.")
        log = open(os.path.join(HERE, "logs", f"{name}.log"), "a")
        proc = subprocess.Popen(node_command(name, port, args), stdout=log, stderr=subprocess.STDOUT)
        pids[name] = proc.pid
    with open(PID_FILE, "w") as f:
        json.dump(pids, f)
    for name, port in selected(args):
        for _ in range(50):
            if is_up(port):
                break
            time.sleep(0.1)
        else:
            stop()
            sys.exit(f"{name} did not start; see logs/{name}.log")
    status()


def alive(pid):
    if os.name == "nt":
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        return os.waitpid(pid, os.WNOHANG) == (0, 0)
    except (ChildProcessError, AttributeError, OSError):
        return True


def status():
    for name, port in NODES:
        info = is_up(port)
        print(f"  {name}  http://127.0.0.1:{port}  " +
              (f"UP, {info['keys']} keys" if info else "DOWN"))


def stop():
    if not os.path.exists(PID_FILE):
        print("Cluster is not running.")
        return
    with open(PID_FILE) as f:
        pids = json.load(f)
    for name, pid in pids.items():
        try:
            os.kill(pid, signal.SIGTERM if hasattr(signal, "SIGTERM") else signal.SIGINT)
        except OSError:
            pass
    for name, pid in pids.items():
        for _ in range(100):
            if not alive(pid):
                break
            time.sleep(0.1)
    os.remove(PID_FILE)
    print("Cluster stopped.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop", "status"])
    parser.add_argument("--fresh", action="store_true", help="delete old data before starting")
    parser.add_argument("--python", action="store_true", help="run the Python store instead of kvnode")
    parser.add_argument("--host", default="127.0.0.1", help="listen address (0.0.0.0 = reachable from other machines)")
    parser.add_argument("--cpus-per-node", type=int, default=0, help="cores each kvnode may use (0 = all)")
    parser.add_argument("--flush-ms", type=int, default=0, help="kvnode group-commit interval (0 = write-through)")
    parser.add_argument("--fast", action="store_true",
                        help="leaderboard mode: no access log, disk writes batched every 50 ms, snapshot only at shutdown")
    parser.add_argument("--nodes", default="", help="start only these, e.g. store1 (one store per machine)")
    parser.add_argument("--no-access-log", action="store_true",
                        help="kvnode: do not record every GET/PUT/DELETE in logs/<store>.access.log")
    a = parser.parse_args()
    {"start": lambda: start(a), "stop": stop, "status": status}[a.action]()