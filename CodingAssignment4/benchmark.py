import argparse
import bisect
import csv
import errno
import hashlib
import json
import multiprocessing as mp
import os
import select
import selectors
import socket
import sys
import time
import uuid
from datetime import datetime
from urllib.parse import urlsplit
from urllib.request import urlopen

# Consistent-hash ring from Coding Assignment 3 (ca3/hash_ring.py is an unchanged copy, so this folder
# runs on its own).
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "ca3"))

from hash_ring import ConsistentHashRing  # noqa: E402

DEFAULT_URLS = "http://127.0.0.1:8081,http://127.0.0.1:8082,http://127.0.0.1:8083"


class FastRing(ConsistentHashRing):

    @staticmethod
    def _hash(value):
        return int.from_bytes(hashlib.sha256(str(value).encode("utf-8")).digest(), "big")

    def get_node(self, key, _sha=hashlib.sha256, _from=int.from_bytes, _bisect=bisect.bisect_left):
        index = _bisect(self.sorted_keys, _from(_sha(key.encode()).digest(), "big"))
        return self.ring[self.sorted_keys[index if index < len(self.sorted_keys) else 0]]


def usable_cpus():
    """CPU cores this program may run on (a server may limit it to fewer than the machine has)."""
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return os.cpu_count() or 2


def default_processes():
    return max(1, round(usable_cpus() * 2 / 3))


class Poller:

    def __init__(self):
        if hasattr(select, "epoll"):
            self.ep = select.epoll()
            self.poll = self._poll_epoll
        else:
            self.sel = selectors.DefaultSelector()
            self.poll = self._poll_sel

    def register(self, fd):
        if hasattr(self, "ep"):
            self.ep.register(fd, select.EPOLLIN)
        else:
            self.sel.register(fd, selectors.EVENT_READ)

    def unregister(self, fd):
        try:
            if hasattr(self, "ep"):
                self.ep.unregister(fd)
            else:
                self.sel.unregister(fd)
        except (KeyError, OSError, ValueError):
            pass

    def _poll_epoll(self, timeout):
        return [fd for fd, _ in self.ep.poll(timeout)]

    def _poll_sel(self, timeout):
        return [key.fd for key, _ in self.sel.select(timeout)]


def connect(address):
    s = socket.create_connection(address, timeout=10)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    s.setblocking(False)
    return s


def send_all(sock, data):
    sent = sock.send(data)
    if sent < len(data):
        sock.setblocking(True)
        try:
            sock.sendall(data[sent:])
        finally:
            sock.setblocking(False)


def parse_response(buf):
    end = buf.find(b"\r\n\r\n")
    if end < 0:
        return None
    head = buf[:end]
    length = 0
    i = head.find(b"\r\nContent-Length:")
    if i < 0:
        i = head.lower().find(b"\r\ncontent-length:")
    if i >= 0:
        j = head.find(b"\r\n", i + 2)
        length = int(head[i + 17:j if j >= 0 else len(head)])
    start = end + 4
    if len(buf) < start + length:
        return None
    return int(head[9:12]), buf[start:start + length], buf[start + length:]


def value_suffix(value):
    v = json.dumps(value)
    return (b'"value":' + json.dumps(value, separators=(",", ":")).encode() + b"}",
            b'"value": ' + v.encode() + b"}")


def value_matches(body, expected, suffixes):
    if body.endswith(suffixes[0]) or body.endswith(suffixes[1]):
        return True
    try:
        return json.loads(body).get("value") == expected
    except ValueError:
        return False


def build_work(phase, keys, values, new_values):
    work = []
    for i, key in enumerate(keys):
        op = phase
        if phase == "mixed":
            op = "get" if i % 2 == 0 else "set"
        if op == "set":
            v = new_values[i] if phase == "mixed" else values[i]
            body = json.dumps({"value": v}).encode()
            req = (f"PUT /{key} HTTP/1.1\r\nHost: kv\r\nContent-Type: application/json\r\n"
                   f"Content-Length: {len(body)}\r\n\r\n").encode() + body
            work.append(("set", key, req, None))
        elif op == "get":
            req = f"GET /{key} HTTP/1.1\r\nHost: kv\r\n\r\n".encode()
            work.append(("get", key, req, (values[i], value_suffix(values[i]))))
        elif op == "delete":
            req = f"DELETE /{key} HTTP/1.1\r\nHost: kv\r\n\r\n".encode()
            work.append(("delete", key, req, None))
        else:
            raise ValueError(phase)
    return work


class Pool:

    def __init__(self, addresses, concurrency):
        self.addresses = addresses
        self.poller = Poller()
        self.owner = {}
        self.socks = [{} for _ in range(concurrency)]
        for w in range(concurrency):
            for url in addresses:
                try:
                    self.open_sock(w, url)
                except OSError:
                    pass        # retried when a request needs it; a failed request counts as an error

    def open_sock(self, w, url):
        s = connect(self.addresses[url])
        self.socks[w][url] = s
        self.owner[s.fileno()] = (w, url)
        self.poller.register(s.fileno())
        return s

    def drop_sock(self, w, url):
        s = self.socks[w].pop(url, None)
        if s is not None:
            self.owner.pop(s.fileno(), None)
            self.poller.unregister(s.fileno())
            s.close()

    def close(self):
        for w in range(len(self.socks)):
            for url in list(self.socks[w]):
                self.drop_sock(w, url)


def run_phase(ring, addresses, work, concurrency, pool=None):
    own_pool = pool is None
    if own_pool:
        pool = Pool(addresses, concurrency)
    poller, owner, socks = pool.poller, pool.owner, pool.socks
    open_sock, drop_sock = pool.open_sock, pool.drop_sock

    latencies = []
    errors = mismatches = 0
    in_flight = [None] * concurrency
    buffers = [b""] * concurrency
    nxt = 0
    total = len(work)
    perf = time.perf_counter
    get_node = ring.get_node

    def start_next(w):
        nonlocal nxt, errors
        while nxt < total:
            op, key, req, expected = work[nxt]
            nxt += 1
            url = get_node(key)
            s = socks[w].get(url)
            try:
                if s is None:
                    s = open_sock(w, url)
                started = perf()
                send_all(s, req)
            except OSError:
                errors += 1
                drop_sock(w, url)
                continue
            in_flight[w] = (op, expected, started, url)
            return True
        in_flight[w] = None
        return False

    busy = sum(start_next(w) for w in range(concurrency))
    while busy:
        ready = poller.poll(10.0)
        if not ready:
            for w in range(concurrency):
                if in_flight[w] is not None:
                    errors += 1
                    drop_sock(w, in_flight[w][3])
                    buffers[w] = b""
                    busy -= 1
                    if start_next(w):
                        busy += 1
            continue
        for fd in ready:
            w, url = owner.get(fd, (None, None))
            if w is None:
                continue
            s = socks[w][url]
            try:
                data = s.recv(65536)
            except OSError as e:
                if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    continue
                data = b""
            flight = in_flight[w]
            if not data:
                drop_sock(w, url)
                if flight is not None and flight[3] == url:
                    errors += 1
                    buffers[w] = b""
                    if not start_next(w):
                        busy -= 1
                continue
            buf = buffers[w] + data
            parsed = parse_response(buf)
            if parsed is None:
                buffers[w] = buf
                continue
            done = perf()
            status, body, _ = parsed
            buffers[w] = b""
            op, expected, started, _ = flight
            if op == "get":
                if status != 200:
                    errors += 1
                elif value_matches(body, expected[0], expected[1]):
                    latencies.append(done - started)
                else:
                    mismatches += 1
            elif status in (200, 201):
                latencies.append(done - started)
            else:
                errors += 1
            if not start_next(w):
                busy -= 1

    if own_pool:
        pool.close()
    return latencies, errors, mismatches


def make_value(i, size):
    text = f"value-{i}-"
    return (text * (size // len(text) + 1))[:size]


def client_process(index, args, phases, barrier, results):
    try:
        ring = FastRing(replicas=args.replicas)
        addresses = {}
        for url in args.url_list:
            ring.add_node(url)
            parts = urlsplit(url)
            addresses[url] = (parts.hostname, parts.port or 80)

        mine = range(index, args.ops, args.processes)
        keys = [f"{args.tag}-{i:08d}" for i in mine]
        values = [make_value(i, args.value_size) for i in mine]
        new_values = [make_value(i + 1, args.value_size) for i in mine]

        pool = Pool(addresses, args.concurrency)

        if args.warmup:
            wk = [f"warmup-{args.tag}-{index}-{i}" for i in range(args.warmup)]
            wv = [make_value(i, args.value_size) for i in range(args.warmup)]
            for p in ("set", "get", "delete"):
                run_phase(ring, addresses, build_work(p, wk, wv, wv), args.concurrency, pool)

        out = {}
        for phase in phases:
            work = build_work(phase, keys, values, new_values)
            if phase == "get" and "mixed" in out:
                work = build_work(phase, keys, [new_values[i] if i % 2 else values[i]
                                                for i in range(len(keys))], new_values)
            barrier.wait()
            start = time.time()
            latencies, errors, mismatches = run_phase(ring, addresses, work, args.concurrency, pool)
            out[phase] = (start, time.time(), latencies, errors, mismatches)
        pool.close()
        results.put((index, out, None))
    except KeyboardInterrupt:
        barrier.abort()
        results.put((index, None, "interrupted"))
    except Exception as e:
        barrier.abort()
        results.put((index, None, f"{type(e).__name__}: {e}"))


def percentile(sorted_values, p):
    if not sorted_values:
        return float("nan")
    return sorted_values[min(len(sorted_values) - 1, int(round(p / 100 * (len(sorted_values) - 1))))]


def summarize(name, parts):
    start = min(p[0] for p in parts)
    end = max(p[1] for p in parts)
    latencies = sorted(x for p in parts for x in p[2])
    errors = sum(p[3] for p in parts)
    mismatches = sum(p[4] for p in parts)
    ok = len(latencies)
    total = ok + errors + mismatches
    seconds = end - start
    return {
        "phase": name.upper(), "requests": total, "ok": ok, "errors": errors, "mismatches": mismatches,
        "error_rate_pct": round(100 * (errors + mismatches) / total, 4) if total else 0.0,
        "seconds": round(seconds, 3),
        "throughput_ops_s": round(ok / seconds, 1) if seconds > 0 else 0.0,
        "avg_ms": round(1000 * sum(latencies) / ok, 4) if ok else float("nan"),
        "p50_ms": round(1000 * percentile(latencies, 50), 4),
        "p95_ms": round(1000 * percentile(latencies, 95), 4),
        "p99_ms": round(1000 * percentile(latencies, 99), 4),
        "_latency_sum": sum(latencies),
    }


def overall(rows):
    total = sum(r["requests"] for r in rows)
    ok = sum(r["ok"] for r in rows)
    bad = sum(r["errors"] + r["mismatches"] for r in rows)
    seconds = sum(r["seconds"] for r in rows)
    return {
        "phase": "OVERALL", "requests": total, "ok": ok,
        "errors": sum(r["errors"] for r in rows), "mismatches": sum(r["mismatches"] for r in rows),
        "error_rate_pct": round(100 * bad / total, 4) if total else 0.0,
        "seconds": round(seconds, 3),
        "throughput_ops_s": round(ok / seconds, 1) if seconds > 0 else 0.0,
        "avg_ms": round(1000 * sum(r["_latency_sum"] for r in rows) / ok, 4) if ok else float("nan"),
        "p50_ms": "", "p95_ms": "", "p99_ms": "",
    }


FIELDS = ["phase", "requests", "ok", "errors", "mismatches", "error_rate_pct", "seconds",
          "throughput_ops_s", "avg_ms", "p50_ms", "p95_ms", "p99_ms"]


def main():
    parser = argparse.ArgumentParser(description="Benchmark a 3-node key-value store")
    parser.add_argument("--urls", default=DEFAULT_URLS, help="comma-separated store URLs")
    parser.add_argument("--ops", type=int, default=300000, help="keys per phase (all processes together)")
    parser.add_argument("--processes", type=int, default=0,
                        help="client processes (default: about 2/3 of the CPU cores)")
    parser.add_argument("--concurrency", type=int, default=8,
                        help="requests in flight per process (one per connection, never pipelined)")
    parser.add_argument("--phases", default="set,get,mixed", help="any of set,get,mixed,delete in order")
    parser.add_argument("--value-size", type=int, default=100, help="characters per value")
    parser.add_argument("--warmup", type=int, default=2000, help="untimed requests per process first")
    parser.add_argument("--replicas", type=int, default=100, help="virtual nodes per store on the ring")
    parser.add_argument("--out-dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "results"))
    parser.add_argument("--label", default="", help="name for this run in results/summary.csv")
    parser.add_argument("--quiet", action="store_true", help="only print the final line")
    parser.add_argument("--tag", default="", help="key prefix (default: random, so every run writes new "
                        "keys). Use the same tag for a SET run, a restart, then a GET run to check durability")
    args = parser.parse_args()

    args.url_list = [u.strip().rstrip("/") for u in args.urls.split(",") if u.strip()]
    args.processes = args.processes if args.processes > 0 else default_processes()
    args.tag = args.tag or "bench-" + uuid.uuid4().hex[:6]
    phases = [p.strip().lower() for p in args.phases.split(",") if p.strip()]
    if any(p not in ("set", "get", "mixed", "delete") for p in phases):
        sys.exit("--phases may only contain set, get, mixed, delete")

    for url in args.url_list:
        try:
            with urlopen(url + "/", timeout=5) as r:
                node = json.loads(r.read()).get("node", "?")
        except OSError as e:
            sys.exit(f"Cannot reach {url}: {e}. Start the cluster first (python3 cluster.py start).")
        if not args.quiet:
            print(f"  {url} is up ({node})")

    if not args.quiet:
        print(f"\nBenchmark: {len(args.url_list)} stores, {args.ops} keys per phase, "
              f"{args.processes} process(es) x {args.concurrency} requests in flight, "
              f"value size {args.value_size}, phases {', '.join(phases)}")

    ctx = mp.get_context("spawn")
    barrier, results = ctx.Barrier(args.processes), ctx.Queue()
    procs = [ctx.Process(target=client_process, args=(i, args, phases, barrier, results))
             for i in range(args.processes)]
    for p in procs:
        p.start()
    per_process, problems = {}, []
    for _ in procs:
        index, out, problem = results.get()
        if problem:
            problems.append(f"client process {index}: {problem}")
        else:
            per_process[index] = out
    for p in procs:
        p.join()
    if problems:
        sys.exit("\n".join(problems))

    rows = [summarize(ph, [per_process[i][ph] for i in per_process]) for ph in phases]
    rows.append(overall(rows))

    if not args.quiet:
        print(f"\n{'phase':<9}{'requests':>10}{'errors':>8}{'err %':>8}{'ops/s':>11}"
              f"{'avg ms':>9}{'p50 ms':>9}{'p95 ms':>9}{'p99 ms':>9}")
        for r in rows:
            print(f"{r['phase']:<9}{r['requests']:>10}{r['errors'] + r['mismatches']:>8}"
                  f"{r['error_rate_pct']:>8}{r['throughput_ops_s']:>11}{r['avg_ms']:>9}"
                  f"{r['p50_ms']:>9}{r['p95_ms']:>9}{r['p99_ms']:>9}")
    o = rows[-1]
    print(f"\nTHROUGHPUT {o['throughput_ops_s']} requests/s | AVERAGE LATENCY {o['avg_ms']} ms | "
          f"ERROR RATE {o['error_rate_pct']} %")

    stamp = datetime.now().isoformat(timespec="seconds")
    label = args.label or f"p{args.processes}_c{args.concurrency}"
    summary = os.path.join(args.out_dir, "summary.csv")
    try:
        save_rows(summary, [{"timestamp": stamp, "label": label, "cpus": usable_cpus(), "ops": args.ops,
                             "concurrency": args.concurrency, "processes": args.processes,
                             "value_size": args.value_size, **r} for r in rows])
        if not args.quiet:
            print(f"Saved to {summary}")
    except OSError as e:
        print(f"(could not save results to {summary}: {e})")


CSV_FIELDS = ["timestamp", "label", "cpus", "ops", "concurrency", "processes", "value_size"] + FIELDS


def save_rows(path, rows):
    """Append rows to the results CSV. A file written with an older column list is rewritten first,
    so every row stays under the right header."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    if os.path.exists(path):
        with open(path, newline="") as f:
            lines = list(csv.reader(f))
        header = lines[0] if lines else None
        if header and header != CSV_FIELDS:
            old = [dict(zip(header if len(r) == len(header) else CSV_FIELDS, r)) for r in lines[1:] if r]
            with open(path, "w", newline="") as out:
                w = csv.DictWriter(out, fieldnames=CSV_FIELDS, extrasaction="ignore")
                w.writeheader()
                w.writerows(old)
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)