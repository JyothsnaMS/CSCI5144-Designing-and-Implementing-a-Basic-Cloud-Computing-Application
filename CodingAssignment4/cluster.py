"""Start, check and stop the 3-node cluster on this computer (no Docker needed).

  python3 cluster.py start          # start store1-3 on ports 8081-8083 (keeps old data)
  python3 cluster.py start --fresh  # delete old data first
  python3 cluster.py status
  python3 cluster.py stop           # stops cleanly: each store saves a final snapshot

Each store is a separate process with its own data folder (data/store1 ...) and log file
(logs/store1.log). Process ids are kept in cluster.pids so `stop` knows what to stop.
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from urllib.request import urlopen

HERE = os.path.dirname(os.path.abspath(__file__))
PID_FILE = os.path.join(HERE, "cluster.pids")
NODES = [("store1", 8081), ("store2", 8082), ("store3", 8083)]


def is_up(port):
    try:
        with urlopen(f"http://127.0.0.1:{port}/", timeout=1) as r:
            return json.loads(r.read())
    except OSError:
        return None


def start(fresh):
    if os.path.exists(PID_FILE):
        sys.exit("Cluster already running (cluster.pids exists). Run: python3 cluster.py stop")
    if fresh:
        shutil.rmtree(os.path.join(HERE, "data"), ignore_errors=True)
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    pids = {}
    for name, port in NODES:
        if is_up(port):
            sys.exit(f"Port {port} is already in use. Stop whatever is running there first.")
        log = open(os.path.join(HERE, "logs", f"{name}.log"), "a")
        proc = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "fast_server.py"), "--port", str(port),
             "--data-dir", os.path.join(HERE, "data", name), "--node-id", name],
            stdout=log, stderr=subprocess.STDOUT)
        pids[name] = proc.pid
    with open(PID_FILE, "w") as f:
        json.dump(pids, f)
    for name, port in NODES:                       # wait until every store answers
        for _ in range(50):
            if is_up(port):
                break
            time.sleep(0.1)
        else:
            stop()
            sys.exit(f"{name} did not start; see logs/{name}.log")
    status()


def alive(pid):
    if os.name == "nt":                            # Windows: os.kill(pid, 0) means something else
        return False
    try:
        os.kill(pid, 0)                            # signal 0 only checks that the process exists
    except OSError:
        return False
    try:                                           # reap it if it is our own finished child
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
    for name, pid in pids.items():                 # wait until each store has saved and exited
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
    a = parser.parse_args()
    {"start": lambda: start(a.fresh), "stop": stop, "status": status}[a.action]()
