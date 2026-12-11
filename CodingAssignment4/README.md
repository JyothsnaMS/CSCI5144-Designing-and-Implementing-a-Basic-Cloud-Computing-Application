# Coding Assignment 4: Distributed Key-Value Store Leaderboard

Ashmitha Ashokkumar & Jyothsna Mysore Santhosh Kumar, CSCI 5144

A 3-node key-value store with client-side consistent hashing, and a benchmark that measures
throughput, average latency and error rate across all three nodes.

## Quick start (one command)

```bash
cd CodingAssignment4
python3 run_leaderboard.py          # on Windows: python run_leaderboard.py
```

That one command:

1. starts 3 fresh store nodes on ports 8081, 8082 and 8083, in fast mode (see below). If any of these
   ports is busy on the machine, it picks 3 free ports instead and says so,
2. tunes the client to the machine (see below; about 1-4 minutes depending on the machine),
3. runs the full benchmark with the chosen settings: 300,000 keys per phase, SET -> GET -> MIXED,
   900,000 requests in total,
4. stops the stores, also after Ctrl-C or an error.

It needs **Python 3.8+ only**: no pip install, no Docker, no Go. Everything it needs is inside this
`CodingAssignment4/` folder. Prebuilt static `kvnode` binaries for Linux, macOS and Windows are in
`kvnode/bin/`. If Go 1.21+ is installed, `kvnode` is rebuilt from source automatically.

The last line is the result:

```
THROUGHPUT 75949.4 requests/s | AVERAGE LATENCY 0.5147 ms | ERROR RATE 0.0 %
```

## Settings for maximum performance (for the evaluator)

**Recommended:** `python3 run_leaderboard.py`, which tunes itself to the machine it runs on. On our 8-core
laptop the best setting was `--processes 5 --concurrency 8` (75,949 req/s, 0.51 ms).

Throughput depends mostly on how much CPU the **client** gets, because a Python client costs more per
request than the Go store. Two knobs matter:

| Option | Meaning | Good values |
|---|---|---|
| `--processes P` | client processes, one per core | about 2/3 of the cores (the rest go to the 3 stores and the kernel) |
| `--concurrency C` | requests in flight per process (1 per connection) | 8 or 16 |

How the automatic tuning works (`tune.py`):

* It counts the CPU cores the program may use (on a server that limits it to some cores, only those).
* **Round 1:** every combination of P in {1/3, 1/2, 2/3, all of the cores} and C in {8, 16} runs once,
  60,000 keys per phase, with the same SET -> GET -> MIXED phases as the real run.
* **Round 2:** the 3 fastest settings run twice more with 100,000 keys per phase.
* The winner has the **highest median throughput over its 3 runs**, so one lucky run cannot pick it.
  Settings within 1% of each other count as a tie, broken by the lower average latency.
* A trial that fails or takes longer than 5 minutes is skipped. If every trial fails, the run goes on
  with the default settings (P = 2/3 of the cores, C = 8).

Other ways to run it:

* `python3 run_leaderboard.py --processes 5 --concurrency 8` fixes the settings and skips tuning.
* `python3 run_leaderboard.py --ops 1000000` makes a longer run, which gives steadier numbers. Any
  `benchmark.py` option can be added this way.
* With the cluster running (`python3 cluster.py start`), `python3 tune.py` runs a wider sweep
  (3 runs per setting) and prints a recommendation.

## Leaderboard mode vs full features

As asked in class, the stores run in **fast mode** by default (`run_leaderboard.py` and
`cluster.py start`), with logging off for speed:

* no per-operation access log,
* disk writes batched every 50 ms instead of one write per PUT,
* a snapshot only at shutdown.

Data still survives a normal stop. A crash can lose at most the last 50 ms of writes. Fast mode gave
about 8% more throughput in our tests.

`--full-features` (on `run_leaderboard.py` or `cluster.py start`) keeps the per-operation access log
(`logs/storeN.access.log`, every GET/PUT/DELETE with a timestamp) and writes every PUT to disk before
replying.

## Running distributed (one store per machine)

On each store machine (A, B, C):

```bash
python3 cluster.py start --fresh --nodes store1 --host 0.0.0.0   # machine A
python3 cluster.py start --fresh --nodes store2 --host 0.0.0.0   # machine B
python3 cluster.py start --fresh --nodes store3 --host 0.0.0.0   # machine C
```

On the client machine (replace A, B, C with their IP addresses):

```bash
python3 tune.py --urls http://A:8081,http://B:8082,http://C:8083          # find the best settings
python3 benchmark.py --urls http://A:8081,http://B:8082,http://C:8083 --processes 8 --concurrency 8
```

Stop a store with `python3 cluster.py stop` on its machine. `--ports 9081,9082,9083` on
`cluster.py start` uses other ports.

## Rules we follow

* **No multi-get or multi-put, and no batching or pipelining.** Every key is its own HTTP/1.1 request
  and response. Each connection has at most one request in flight: the client sends a request, waits
  for the complete response, checks it, and only then sends the next one.
* **Every GET is checked**: the value read back must equal the value written, otherwise it counts as a
  mismatch, which is an error. `tests/test_benchmark.py` corrupts one key and checks it is caught.
* **Consistent hashing is done for every request inside the timed loop**, using the Coding Assignment 3
  ring: SHA-256, 100 virtual nodes per store.
* **Honest timing.** For each phase, throughput = successful requests / wall-clock time from the first
  client's start to the last client's finish. OVERALL = all successful requests / the sum of the phase
  times. Failed requests never count towards throughput. Latency is measured per request, from send to
  full response. Building the request bytes, which is pure client-side work, happens before the clock
  starts, as in the Coding Assignment 1 script.

## Changes from the Coding Assignment 1 benchmark script

`benchmark.py` started from the provided Coding Assignment 1 script
(`../CodingAssignment1and2/benchmark.py`). What stayed the same, and what changed:

| | Coding Assignment 1 script | `benchmark.py` (this assignment) |
|---|---|---|
| Stores | one URL (`BASE_URL`) | 3 stores; every key is sent to its owner, chosen by consistent hashing (CA3 ring: SHA-256, 100 virtual nodes per store) for each request inside the timed loop |
| Operations | SET, then GET | SET, GET, MIXED (50% GET, 50% update), optional DELETE |
| Request size | 300 keys | 300,000 keys per phase (`--ops`) |
| Clients | 3 threads with `requests.Session` | P processes (`--processes`), each with C keep-alive connections (`--concurrency`) driven by one `epoll` loop (a selector on macOS and Windows) |
| One request at a time per connection | yes | yes: no batching, no multi-get or multi-put, no pipelining |
| Work prepared before the clock starts | yes (the queue is filled before the barrier) | yes (request bytes are built before the barrier) |
| Start together | `threading.Barrier` | `multiprocessing.Barrier`, once per phase |
| Every GET checked against the value written | yes | yes; a wrong value counts as an error |
| Metrics | ok / mismatch / error counts, ops/s, average and p99 latency | throughput, average latency and **error rate %**, plus p50/p95/p99, per phase and overall |
| Results | printed | printed and appended to `results/summary.csv` |
| Dependencies | `requests` | Python standard library only |

Why: the provided script measured the client more than the stores. A thread per request in flight and
the `requests` library cost far more CPU per request than our store does, so the client is now as light
as we could make it while keeping one request per connection at a time.

## Results

All runs: 3 stores, 900,000 requests (SET + GET + MIXED), 0 errors.

| Machine | Setup | Throughput (req/s) | Avg latency |
|---|---|---|---|
| Our laptop (Windows, 8 cores) | fast mode, `--processes 5 --concurrency 8` | **75,949** | **0.51 ms** |
| Our laptop (Windows, 8 cores) | fast mode, 4 x 16 (picked by our first, single-run tuning) | 58,955 | 1.07 ms |
| Our laptop (Windows, 8 cores) | full features, `--processes 2 --concurrency 8` | 46,216 | 0.34 ms |
| 2-core Linux VM | fast mode, 2 x 16 | 103,253 | 0.30 ms |
| 2-core Linux VM | full features, 2 x 16 | 95,253 | 0.32 ms |
| 2-core Linux VM | CA4 v1 (Python asyncio stores + asyncio benchmark), 2 x 16 | 54,555 - 60,096 | 0.51 - 0.56 ms |

On the same Linux VM, the Go stores with the new client gave about 1.7x the throughput of our first
Python version, at about 40% lower latency. Linux is faster than Windows here, because the client
uses `epoll` on Linux and a slower fallback on Windows.

Every run on our laptop is in `results/summary.csv`. The 2-core Linux VM rows were measured on a
separate virtual machine with the same commands; those runs are recorded in that VM's own
`results/summary.csv`, which is not part of this folder.

## Design

```
 benchmark.py  (P processes x C workers, each worker has 1 keep-alive connection per store)
      |  key --SHA-256 ring (CA3 hash_ring.py)--> owning store, sent directly (one hop, no router)
      +--------------> store1 :8081  (kvnode)
      +--------------> store2 :8082  (kvnode)
      +--------------> store3 :8083  (kvnode)
```

**Store node: `kvnode/main.go` (Go, standard library only).** It keeps the same HTTP API as
Assignments 1-3, so the old clients and tests still work:

| Request | Response |
|---|---|
| `GET /<key>` | 200 `{"key","value"}`, or 404 |
| `PUT` or `POST /<key>` with body `{"value": <any JSON>}` | 201 created, or 200 updated |
| `DELETE /<key>` | 200, or 404 |
| `GET /` | health check |
| `GET /admin/keys` | list of keys |

* **Why Go:** goroutines spread connections over every core, and one compiled binary has no
  dependencies. The Python v1 store spent most of its time in the interpreter and was limited to one
  core per node by the GIL.
* **Small HTTP/1.1 parser** on buffered readers and writers. No framework, keep-alive, buffers reused
  per connection, so almost no memory allocation per request.
* **Concurrency:** 256 shards, each a map with its own read/write lock. Requests for different keys
  rarely contend. Concurrent PUT/DELETE on the same key are serialised by that key's shard lock, so the
  last writer wins and a value is never torn. Tested with `go test -race`.
* **Persistence:** every PUT and DELETE is appended to a write-ahead log (`wal-N.log`, with a
  nanosecond timestamp). Snapshots are fuzzy: the log is switched first, then the shards are copied one
  at a time while writes continue, then older logs are deleted. On start, the snapshot is loaded and
  newer logs are replayed. `--fsync` also survives power loss.
* **Errors:** 400 for bad JSON or a bad key, 404 for a missing key, 405 for a wrong method, 413 for a
  body over 1 MiB, 500 for a storage failure. Each comes with a JSON error message.

**Benchmark: `benchmark.py` (Python standard library only).** The Python v1 client used asyncio
streams, which cost several coroutine switches per request. The new client runs one `epoll` loop per
process over raw non-blocking sockets, and each process keeps its connections open across all phases.
Processes start each phase together behind a barrier.

## Challenges and how we solved them

* **The Python client was the bottleneck.** We replaced asyncio streams with a raw `epoll` loop and
  used one process per core.
* **Each Python store was limited to one core by the GIL.** We rewrote the store node in Go, keeping
  the same API.
* **Windows ran out of network ports (`WinError 10048`)** because every phase opened new connections
  and Windows keeps closed ports locked for about 2 minutes. Each client process now reuses its
  connections across all phases.
* **Tuning picked the wrong settings.** Our first tuning ran each setting once on a short SET+GET run,
  and one lucky trial could win: on our laptop it chose 4 x 16 (58,955 req/s) although 5 x 8 reached
  75,949. Tuning now uses the same phases as the real run, re-runs the 3 fastest settings, and picks
  the best median of 3 runs.
* **Keeping persistence without slowing PUTs.** We used a write-ahead log with batched writes and
  fuzzy snapshots that don't block writers.

## Durability demo

```bash
python3 cluster.py start --fresh
python3 benchmark.py --phases set --tag demo        # write 300,000 keys
python3 cluster.py stop && python3 cluster.py start # restart (keeps data)
python3 benchmark.py --phases get --tag demo        # reads every key back: ERROR RATE 0.0 %
python3 cluster.py stop
```

## Tests

```bash
python3 -m pytest -q          # 25 tests: API + persistence on both stores, benchmark checks, tuning and cluster tools
cd kvnode && go test -race .  # concurrent same-key writes + snapshots, then exact recovery
```

## Directory structure

```
CodingAssignment4/
├── run_leaderboard.py        one command: fresh cluster -> tuning -> full benchmark -> stop
├── benchmark.py              leaderboard benchmark (modified Coding Assignment 1 script)
├── tune.py                   finds the best --processes / --concurrency for a machine
├── cluster.py                start / status / stop the 3 stores
├── build.py                  finds the right kvnode binary, or builds it with Go
├── kvnode/                   the store node (Go, standard library only)
│   ├── main.go
│   ├── main_test.go
│   ├── go.mod
│   └── bin/                  prebuilt binaries: linux-amd64, linux-arm64, darwin-amd64,
│                             darwin-arm64, windows-amd64.exe
├── ca3/                      unchanged copies of the Coding Assignment 3 files we reuse
│   ├── hash_ring.py          consistent-hash ring used by the benchmark
│   └── store.py              storage used by the Python fallback store
├── fast_server.py            CA4 v1 Python asyncio store (fallback: cluster.py start --python)
├── benchmark_asyncio.py      CA4 v1 asyncio benchmark (kept for comparison)
├── tests/                    pytest suites
├── results/                  summary.csv (every benchmark run), tuning.csv (from tune.py)
├── Dockerfile, docker-compose.yaml   optional Docker setup
├── pytest.ini
└── README.md
```

Created while running (not part of the submission): `data/` (store data), `logs/` (store logs),
`cluster.pids`, `results/tuning_runs/`.

## Manifest

| File | Purpose |
|---|---|
| `run_leaderboard.py` | one command: fresh cluster (fast mode) -> tuning -> full benchmark -> stop |
| `benchmark.py` | leaderboard benchmark (modified Coding Assignment 1 script) |
| `tune.py` | tuning of client settings; recommends `--processes` / `--concurrency` |
| `cluster.py` | start / status / stop the stores (all 3 here, or one per machine with `--nodes`) |
| `build.py` | finds the right `kvnode` binary or builds it with Go (`python3 build.py --all`) |
| `kvnode/main.go`, `kvnode/go.mod` | Go store node (source) |
| `kvnode/main_test.go` | Go tests (concurrency, recovery, request parsing) |
| `kvnode/bin/kvnode-*` | prebuilt static binaries: Linux and macOS (x86-64, ARM), Windows (x86-64) |
| `ca3/hash_ring.py`, `ca3/store.py` | unchanged copies of Coding Assignment 3 code, so this folder runs on its own |
| `fast_server.py` | CA4 v1 Python asyncio store (fallback: `cluster.py start --python`) |
| `benchmark_asyncio.py` | CA4 v1 asyncio benchmark (kept for comparison) |
| `tests/test_fast_server.py` | API and persistence tests, run against both stores |
| `tests/test_benchmark.py` | end-to-end benchmark tests (key spread, wrong values caught, missing store) |
| `tests/test_tools.py` | tuning choice, results file, port and cluster-file handling |
| `Dockerfile`, `docker-compose.yaml` | optional Docker setup (multi-stage Go build) |
| `results/` | `summary.csv` (every run of benchmark.py), `tuning.csv` (from tune.py) |

## Assumptions and limits

* Keys are 1-256 characters with no `/`. Values are any JSON up to 1 MiB.
* No replication: if a node is down, its keys return errors. The leaderboard allows some failures, but
  a fresh cluster gives 0 %.
* Laptop numbers vary between runs (background apps, battery mode, CPU heat). Run on mains power with
  other apps closed.
* Docker works but is slower for the leaderboard, because port forwarding adds a userspace proxy hop.
* Tested with `run_leaderboard.py` and the test suite on Linux (Python 3.12) and macOS (Intel, Python
  3.12, no Go installed). `pytest` is only needed to run the tests.
