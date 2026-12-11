"""Start, check and stop the 3 store nodes on this machine.

    python3 cluster.py start [--fresh]       # 3 stores on ports 8081, 8082, 8083 (fast mode)
    python3 cluster.py status
    python3 cluster.py stop
"""
import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.request import urlopen

from build import find_kvnode

HERE = os.path.dirname(os.path.abspath(__file__))
PID_FILE = os.path.join(HERE, "cluster.pids")
NAMES = ["store1", "store2", "store3"]
DEFAULT_PORTS = [8081, 8082, 8083]


def is_up(port):
    """The store's health answer ({"node": ..., "keys": ...}), or None if nothing answers like a store."""
    try:
        with urlopen(f"http://127.0.0.1:{port}/", timeout=1) as r:
            info = json.loads(r.read())
        return info if isinstance(info, dict) and "node" in info else None
    except (OSError, ValueError):
        return None


def port_free(port):
    """True if nothing listens on the port and a store could bind it."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        return False                              # something accepted a connection
    except OSError:
        pass
    with socket.socket() as s:
        if os.name == "posix":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # same as the stores do
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def parse_ports(text):
    try:
        ports = [int(p) for p in text.split(",")]
    except ValueError:
        ports = []
    if len(ports) != 3 or len(set(ports)) != 3 or not all(0 < p < 65536 for p in ports):
        sys.exit(f"--ports needs 3 different port numbers, e.g. 8081,8082,8083 (got {text!r})")
    return ports


def read_pids():
    """{name: (pid, port)} from cluster.pids, or {} if there is none."""
    try:
        with open(PID_FILE) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for i, (name, v) in enumerate(raw.items()):
        if isinstance(v, dict):
            out[name] = (int(v["pid"]), int(v["port"]))
        else:                                    # older format: {name: pid}
            out[name] = (int(v), dict(zip(NAMES, DEFAULT_PORTS)).get(name, DEFAULT_PORTS[i % 3]))
    return out


def node_command(name, port, args):
    data_dir = os.path.join(HERE, "data", name)
    common = ["--host", args.host, "--port", str(port), "--data-dir", data_dir, "--node-id", name]
    kvnode = None if args.python else find_kvnode()
    if kvnode:
        extra = ["--cpus", str(args.cpus_per_node)] if args.cpus_per_node else []
        if not args.full_features:
            extra += ["--flush-ms", "50", "--snapshot-sec", "0"]
        else:
            if not args.no_access_log:
                extra += ["--access-log", os.path.join(HERE, "logs", f"{name}.access.log")]
            if args.flush_ms:
                extra += ["--flush-ms", str(args.flush_ms)]
        return [kvnode] + common + extra
    if not args.python:
        print("WARNING: no kvnode binary works on this machine; using the slower Python store "
              "(fast_server.py). Install Go (https://go.dev/dl/) to build kvnode.", flush=True)
    return [sys.executable, os.path.join(HERE, "fast_server.py")] + common


def selected(args, ports):
    nodes = list(zip(NAMES, ports))
    if not args.nodes:
        return nodes
    wanted = [n.strip() for n in args.nodes.split(",")]
    unknown = [n for n in wanted if n not in NAMES]
    if unknown:
        sys.exit(f"Unknown node(s): {', '.join(unknown)}. Use store1, store2, store3.")
    return [(n, p) for n, p in nodes if n in wanted]


def log_tail(name, lines=5):
    try:
        with open(os.path.join(HERE, "logs", f"{name}.log"), errors="replace") as f:
            return "".join(f.readlines()[-lines:])
    except OSError:
        return ""


def start(args):
    if os.path.exists(PID_FILE):
        running = [n for n, (_, port) in read_pids().items() if is_up(port)]
        if running:
            sys.exit(f"Cluster already running ({', '.join(running)}). Run: python3 cluster.py stop")
        os.remove(PID_FILE)                      # left over from a run that was killed
    ports = parse_ports(args.ports)
    nodes = selected(args, ports)
    for name, port in nodes:
        if not port_free(port):
            sys.exit(f"Port {port} is already in use. Stop whatever is running there, or pick other "
                     f"ports, e.g. --ports 9081,9082,9083")
    if args.fresh:
        shutil.rmtree(os.path.join(HERE, "data"), ignore_errors=True)
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    procs = {}
    for name, port in nodes:
        with open(os.path.join(HERE, "logs", f"{name}.log"), "a") as log:
            procs[name] = (subprocess.Popen(node_command(name, port, args), stdout=log,
                                            stderr=subprocess.STDOUT), port)
    with open(PID_FILE, "w") as f:
        json.dump({n: {"pid": p.pid, "port": port} for n, (p, port) in procs.items()}, f)
    deadline = time.time() + 30
    for name, (proc, port) in procs.items():
        while not is_up(port):
            if proc.poll() is not None or time.time() > deadline:
                stop()
                sys.exit(f"{name} did not start (see logs/{name}.log):\n{log_tail(name)}")
            time.sleep(0.1)
    status()


def process_is_store(pid):
    """True if pid is one of our store processes (guards against a reused pid)."""
    try:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, timeout=10).stdout
        elif os.path.exists(f"/proc/{pid}/cmdline"):
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                out = f.read().decode(errors="replace")
        else:
            out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                                 capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "kvnode" in out or "fast_server" in out


def alive(pid):
    if os.name == "nt":
        return process_is_store(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        return os.waitpid(pid, os.WNOHANG) == (0, 0)
    except (ChildProcessError, OSError):
        return True


def status():
    entries = read_pids() or {n: (None, p) for n, p in zip(NAMES, DEFAULT_PORTS)}
    for name, (_, port) in entries.items():
        info = is_up(port)
        print(f"  {name}  http://127.0.0.1:{port}  " + (f"UP, {info['keys']} keys" if info else "DOWN"),
              flush=True)


def stop():
    if not os.path.exists(PID_FILE):
        print("Cluster is not running.")
        return
    entries = read_pids()
    targets = []
    for name, (pid, port) in entries.items():
        info = is_up(port)
        if (info and info.get("node") == name) or process_is_store(pid):
            try:
                os.kill(pid, signal.SIGTERM)
                targets.append((pid, port))
            except OSError:
                pass
    deadline = time.time() + 15                   # the stores save a snapshot before exiting
    for pid, port in targets:
        while (alive(pid) or is_up(port)) and time.time() < deadline:
            time.sleep(0.1)
    try:
        os.remove(PID_FILE)
    except OSError:
        pass
    print("Cluster stopped.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop", "status"])
    parser.add_argument("--fresh", action="store_true", help="delete old data before starting")
    parser.add_argument("--ports", default=",".join(map(str, DEFAULT_PORTS)),
                        help="ports for store1,store2,store3 (default 8081,8082,8083)")
    parser.add_argument("--python", action="store_true", help="run the Python store instead of kvnode")
    parser.add_argument("--host", default="127.0.0.1", help="listen address (0.0.0.0 = reachable from other machines)")
    parser.add_argument("--cpus-per-node", type=int, default=0, help="cores each kvnode may use (0 = all)")
    parser.add_argument("--full-features", action="store_true",
                        help="keep the per-operation access log and write every PUT to disk at once (slower)")
    parser.add_argument("--fast", action="store_true",
                        help="leaderboard mode (the default): no access log, disk writes batched every 50 ms, "
                             "snapshot only at shutdown")
    parser.add_argument("--flush-ms", type=int, default=0, help="with --full-features: group-commit interval")
    parser.add_argument("--nodes", default="", help="start only these, e.g. store1 (one store per machine)")
    parser.add_argument("--no-access-log", action="store_true",
                        help="with --full-features: do not write logs/<store>.access.log")
    a = parser.parse_args()
    {"start": lambda: start(a), "stop": stop, "status": status}[a.action]()
