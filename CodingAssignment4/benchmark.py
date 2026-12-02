"""Leaderboard benchmark for the 3-node key-value store (Coding Assignment 4).

Based on the Coding Assignment 1 benchmark (write every key, then read every key back and check
its value), changed in four ways:

1. Three nodes, consistent hashing in the client. Every key is hashed with the same ring as
   Coding Assignment 3 (hash_ring.py: SHA-256, 100 virtual nodes per store) and sent straight to
   the store that owns it. There is no router in between, so every request is one network hop.
2. Many requests in flight. Each process runs CONCURRENCY workers on one asyncio event loop.
   Each worker keeps one open (keep-alive) connection to each store.
3. Several client processes (--processes) so the client can use more than one CPU core.
   All processes start each phase at the same moment; the phase time is from the first start
   to the last finish.
4. A variety of operations: SET (write new keys), GET (read them back and check each value),
   MIXED (half reads, half updates), and optionally DELETE.

Reported per phase and overall:
  throughput    = successful requests / seconds
  average latency (ms) and p50 / p95 / p99
  error rate    = (failed requests + wrong values) / all requests, in %

Only the Python standard library is needed.

Examples:
  python3 benchmark.py                                  # 3 local stores on ports 8081-8083
  python3 benchmark.py --ops 50000 --concurrency 16 --processes 2
  python3 benchmark.py --urls http://store1:8080,http://store2:8080,http://store3:8080
"""
import argparse
import asyncio
import csv
import json
import multiprocessing as mp
import os
import statistics
import sys
import time
import uuid
from datetime import datetime
from urllib.parse import urlsplit
from urllib.request import urlopen

# Reuse the Coding Assignment 3 hash ring instead of copying it into this folder.
CA3_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "CodingAssignment3")
sys.path.insert(0, os.path.abspath(CA3_DIR))

from hash_ring import ConsistentHashRing  # noqa: E402  (CodingAssignment3/hash_ring.py)

DEFAULT_URLS = "http://127.0.0.1:8081,http://127.0.0.1:8082,http://127.0.0.1:8083"


# ---------- A minimal HTTP/1.1 keep-alive client ----------

class Connection:
    """One open TCP connection to one store. Sends a request and reads the full response."""

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.reader = self.writer = None

    async def request(self, method, path, body=b""):
        if self.writer is None:
            self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        self.writer.write(
            f"{method} {path} HTTP/1.1\r\nHost: {self.host}:{self.port}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        head = await self.reader.readuntil(b"\r\n\r\n")
        status = int(head[9:12])
        length = 0
        for line in head.split(b"\r\n")[1:]:
            if line[:15].lower() == b"content-length:":
                length = int(line[15:])
        data = await self.reader.readexactly(length) if length else b""
        return status, data

    def close(self):
        if self.writer is not None:
            self.writer.close()
            self.reader = self.writer = None


# ---------- One phase inside one process ----------

async def one_request(conn, op, key, value):
    """Returns 'ok', 'mismatch' or 'error'."""
    if op == "set":
        status, _ = await conn.request("PUT", "/" + key, json.dumps({"value": value}).encode())
        return "ok" if status in (200, 201) else "error"
    if op == "get":
        status, data = await conn.request("GET", "/" + key)
        if status != 200:
            return "error"
        return "ok" if json.loads(data).get("value") == value else "mismatch"
    if op == "delete":
        status, _ = await conn.request("DELETE", "/" + key)
        return "ok" if status == 200 else "error"
    raise ValueError(op)


async def run_phase(ring, addresses, work, concurrency):
    """work = list of (op, key, value). Returns (latencies_seconds, errors, mismatches)."""
    latencies, counts = [], {"error": 0, "mismatch": 0}
    next_item = 0

    async def worker():
        nonlocal next_item
        conns = {url: Connection(*addresses[url]) for url in addresses}
        while next_item < len(work):
            op, key, value = work[next_item]
            next_item += 1
            conn = conns[ring.get_node(key)]          # consistent hashing picks the store
            started = time.perf_counter()
            try:
                result = await one_request(conn, op, key, value)
            except (OSError, asyncio.IncompleteReadError, ValueError):
                result = "error"
                conn.close()                          # reconnect on the next request
            elapsed = time.perf_counter() - started
            if result == "ok":
                latencies.append(elapsed)
            else:
                counts[result] += 1
        for conn in conns.values():
            conn.close()

    await asyncio.gather(*(worker() for _ in range(concurrency)))
    return latencies, counts["error"], counts["mismatch"]


def make_work(phase, keys, values, new_values):
    if phase == "set":
        return [("set", k, v) for k, v in zip(keys, values)]
    if phase == "get":
        return [("get", k, v) for k, v in zip(keys, values)]
    if phase == "mixed":       # even positions: read and check; odd positions: update
        return [("get", k, v) if i % 2 == 0 else ("set", k, nv)
                for i, (k, v, nv) in enumerate(zip(keys, values, new_values))]
    if phase == "delete":
        return [("delete", k, None) for k in keys]
    raise ValueError(phase)


def client_process(index, args, phases, barrier, results):
    """Runs every phase on this process's share of the keys and reports the raw numbers."""
    ring = ConsistentHashRing(replicas=args.replicas)
    addresses = {}
    for url in args.url_list:
        ring.add_node(url)
        parts = urlsplit(url)
        addresses[url] = (parts.hostname, parts.port or 80)

    mine = range(index, args.ops, args.processes)                # every Nth key
    keys = [f"{args.tag}-{i:07d}" for i in mine]
    values = [make_value(i, args.value_size) for i in mine]
    new_values = [make_value(i + 1, args.value_size) for i in mine]

    async def main():
        if args.warmup:                                           # untimed: open connections
            wk = [f"warmup-{args.tag}-{index}-{i}" for i in range(args.warmup)]
            wv = [make_value(i, args.value_size) for i in range(args.warmup)]
            for p in ("set", "get", "delete"):
                await run_phase(ring, addresses, make_work(p, wk, wv, wv), args.concurrency)
        out = {}
        for phase in phases:
            work = make_work(phase, keys, values, new_values)
            await asyncio.get_running_loop().run_in_executor(None, barrier.wait)   # start together
            start = time.time()
            latencies, errors, mismatches = await run_phase(ring, addresses, work, args.concurrency)
            out[phase] = (start, time.time(), latencies, errors, mismatches)
        return out

    results.put((index, asyncio.run(main())))


def make_value(i, size):
    text = f"value-{i}-"
    return (text * (size // len(text) + 1))[:size]


# ---------- Statistics and reporting ----------

def percentile(sorted_values, p):
    if not sorted_values:
        return float("nan")
    return sorted_values[min(len(sorted_values) - 1, int(round(p / 100 * (len(sorted_values) - 1))))]


def summarize(name, parts):
    """parts = list of (start, end, latencies, errors, mismatches), one per process."""
    start = min(p[0] for p in parts)
    end = max(p[1] for p in parts)
    latencies = sorted(x for p in parts for x in p[2])
    errors = sum(p[3] for p in parts)
    mismatches = sum(p[4] for p in parts)
    ok = len(latencies)
    total = ok + errors + mismatches
    seconds = end - start
    return {
        "phase": name, "requests": total, "ok": ok, "errors": errors, "mismatches": mismatches,
        "error_rate_pct": round(100 * (errors + mismatches) / total, 4) if total else 0.0,
        "seconds": round(seconds, 3),
        "throughput_ops_s": round(ok / seconds, 1) if seconds > 0 else 0.0,
        "avg_ms": round(1000 * statistics.mean(latencies), 3) if latencies else float("nan"),
        "p50_ms": round(1000 * percentile(latencies, 50), 3),
        "p95_ms": round(1000 * percentile(latencies, 95), 3),
        "p99_ms": round(1000 * percentile(latencies, 99), 3),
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
        "avg_ms": round(1000 * sum(r["_latency_sum"] for r in rows) / ok, 3) if ok else float("nan"),
        "p50_ms": "", "p95_ms": "", "p99_ms": "",
    }


FIELDS = ["phase", "requests", "ok", "errors", "mismatches", "error_rate_pct", "seconds",
          "throughput_ops_s", "avg_ms", "p50_ms", "p95_ms", "p99_ms"]


def main():
    parser = argparse.ArgumentParser(description="Benchmark a 3-node key-value store")
    parser.add_argument("--urls", default=DEFAULT_URLS, help="comma-separated store URLs")
    parser.add_argument("--ops", type=int, default=30000, help="keys per phase (all processes together)")
    parser.add_argument("--concurrency", type=int, default=16, help="requests in flight per process")
    parser.add_argument("--processes", type=int, default=0,
                        help="client processes (default: 1 on a 2-core laptop, 2 on bigger ones)")
    parser.add_argument("--value-size", type=int, default=100, help="characters per value")
    parser.add_argument("--warmup", type=int, default=500, help="untimed requests per process first")
    parser.add_argument("--replicas", type=int, default=100, help="virtual nodes per store on the ring")
    parser.add_argument("--delete", action="store_true", help="also time a DELETE phase at the end")
    parser.add_argument("--out-dir", default="results")
    parser.add_argument("--label", default="", help="name for this run in results/summary.csv")
    args = parser.parse_args()

    args.url_list = [u.strip().rstrip("/") for u in args.urls.split(",") if u.strip()]
    if args.processes <= 0:
        args.processes = max(1, min(2, (os.cpu_count() or 2) // 2))
    args.tag = "bench-" + uuid.uuid4().hex[:6]                       # new keys every run

    for url in args.url_list:                                        # fail fast if a store is down
        try:
            with urlopen(url + "/", timeout=5) as r:
                node = json.loads(r.read()).get("node", "?")
        except OSError as e:
            sys.exit(f"Cannot reach {url}: {e}. Start the cluster first (python3 cluster.py start).")
        print(f"  {url} is up ({node})")

    phases = ["set", "get", "mixed"] + (["delete"] if args.delete else [])
    print(f"\nBenchmark: {len(args.url_list)} stores, {args.ops} keys per phase, "
          f"{args.processes} process(es) x {args.concurrency} concurrent requests, "
          f"value size {args.value_size}, phases {', '.join(phases)}")

    ctx = mp.get_context("spawn")                                    # same behaviour on Mac/Linux/Windows
    barrier, results = ctx.Barrier(args.processes), ctx.Queue()
    procs = [ctx.Process(target=client_process, args=(i, args, phases, barrier, results))
             for i in range(args.processes)]
    for p in procs:
        p.start()
    per_process = dict(results.get() for _ in procs)
    for p in procs:
        p.join()

    rows = [summarize(ph, [per_process[i][ph] for i in per_process]) for ph in phases]
    rows.append(overall(rows))

    print(f"\n{'phase':<9}{'requests':>9}{'errors':>8}{'err %':>8}{'ops/s':>11}"
          f"{'avg ms':>9}{'p50 ms':>9}{'p95 ms':>9}{'p99 ms':>9}")
    for r in rows:
        print(f"{r['phase']:<9}{r['requests']:>9}{r['errors'] + r['mismatches']:>8}{r['error_rate_pct']:>8}"
              f"{r['throughput_ops_s']:>11}{r['avg_ms']:>9}{r['p50_ms']:>9}{r['p95_ms']:>9}{r['p99_ms']:>9}")
    o = rows[-1]
    print(f"\nTHROUGHPUT {o['throughput_ops_s']} requests/s | AVERAGE LATENCY {o['avg_ms']} ms | "
          f"ERROR RATE {o['error_rate_pct']} %")

    os.makedirs(args.out_dir, exist_ok=True)
    stamp = datetime.now().isoformat(timespec="seconds")
    label = args.label or f"c{args.concurrency}_p{args.processes}"
    summary = os.path.join(args.out_dir, "summary.csv")
    new = not os.path.exists(summary)
    with open(summary, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["timestamp", "label", "ops", "concurrency", "processes",
                                          "value_size"] + FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in rows:
            w.writerow({"timestamp": stamp, "label": label, "ops": args.ops, "concurrency": args.concurrency,
                        "processes": args.processes, "value_size": args.value_size, **r})
    print(f"Saved to {summary}")
    if o["errors"] or o["mismatches"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
