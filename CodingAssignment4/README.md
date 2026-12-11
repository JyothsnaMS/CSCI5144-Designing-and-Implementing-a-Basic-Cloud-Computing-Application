\# Coding Assignment 4: Distributed Key-Value Store Leaderboard



Ashmitha Ashokkumar \& Jyothsna Mysore Santhosh Kumar, CSCI 5144



A 3-node key-value store with client-side consistent hashing, and a benchmark that measures

throughput, average latency and error rate across all three nodes.



\## Quick start (one command)



```bash

cd CodingAssignment4

python3 run\_leaderboard.py          # on Windows: python run\_leaderboard.py

```



That one command:



1\. starts 3 fresh store nodes on ports 8081, 8082 and 8083, in fast mode (see below),

2\. tunes itself to the machine with a quick sweep of client settings (\~30–60 s),

3\. runs the full benchmark with the best settings: 300,000 keys per phase, SET → GET → MIXED,

&#x20;  900,000 requests in total,

4\. stops the cluster.



It needs \*\*Python 3.8+ only\*\*: no pip install, no Docker, no Go. Prebuilt static `kvnode` binaries for

Linux, macOS and Windows are in `kvnode/bin/`. If Go is installed, `kvnode` is rebuilt from source

automatically.



The last line is the result:



```

THROUGHPUT 75949.4 requests/s | AVERAGE LATENCY 0.5147 ms | ERROR RATE 0.0 %

```



\## Settings for maximum performance (for the evaluator)



\*\*Recommended:\*\* `python3 run\_leaderboard.py`, which auto-tunes to the machine. On our 8-core laptop the

best fixed setting was `python3 run\_leaderboard.py --processes 5 --concurrency 8` (75,949 req/s, 0.51 ms).



Throughput depends mostly on how much CPU the \*\*client\*\* gets, because a Python client costs more per

request than the Go store. Two knobs matter:



| Option | Meaning | Good values |

|---|---|---|

| `--processes P` | client processes, one per core | about 2/3 of the cores (the rest go to the 3 stores and the kernel) |

| `--concurrency C` | requests in flight per process (1 per connection) | 8 or 16 for throughput; 4 for the lowest latency |



\* `python3 run\_leaderboard.py` picks P and C automatically: highest throughput, then lowest latency

&#x20; among settings within 3% of the best.

\* `python3 run\_leaderboard.py --processes 24 --concurrency 8` fixes the settings and skips tuning.

\* With the cluster running (`python3 cluster.py start --fast`), `python3 tune.py --repeats 3` runs a

&#x20; wider sweep and prints a recommendation.

\* Bigger runs give steadier numbers: `python3 run\_leaderboard.py --ops 1000000`.



\## Leaderboard mode vs full features



As asked in class, `run\_leaderboard.py` starts the stores in \*\*fast mode\*\*, with logging off for speed:



\* no per-operation access log,

\* disk writes batched every 50 ms instead of one write per PUT,

\* a snapshot only at shutdown.



Data still survives a normal stop. A crash can lose at most the last 50 ms of writes. Fast mode gave

about 8% more throughput in our tests.



`python3 run\_leaderboard.py --full-features` keeps the per-operation access log

(`logs/storeN.access.log`, every GET/PUT/DELETE with a timestamp) and writes every PUT to disk before

replying.



\## Running distributed (one store per machine)



On each store machine (A, B, C):



```bash

python3 cluster.py start --fresh --fast --nodes store1 --host 0.0.0.0   # machine A

python3 cluster.py start --fresh --fast --nodes store2 --host 0.0.0.0   # machine B

python3 cluster.py start --fresh --fast --nodes store3 --host 0.0.0.0   # machine C

```



On the client machine (replace A, B, C with their IP addresses):



```bash

python3 tune.py --urls http://A:8081,http://B:8082,http://C:8083          # find the best settings

python3 benchmark.py --urls http://A:8081,http://B:8082,http://C:8083 --processes 8 --concurrency 8

```



Stop a store with `python3 cluster.py stop` on its machine.



\## Rules we follow



\* \*\*No multi-get or multi-put, and no batching or pipelining.\*\* Every key is its own HTTP/1.1 request

&#x20; and response. Each connection has at most one request in flight: the client sends a request, waits

&#x20; for the complete response, checks it, and only then sends the next one.

\* \*\*Every GET is checked\*\*: the value read back must equal the value written, otherwise it counts as a

&#x20; mismatch, which is an error. `tests/test\_benchmark.py` corrupts one key and checks it is caught.

\* \*\*Consistent hashing is done for every request inside the timed loop\*\*, using the Coding Assignment 3

&#x20; ring: SHA-256, 100 virtual nodes per store.

\* \*\*Honest timing.\*\* Throughput = successful requests ÷ wall-clock time from the first client's start

&#x20; to the last client's finish. Latency is measured per request, from send to full response. Building the

&#x20; request bytes, which is pure client-side work, happens before the clock starts.



\## Results



All runs: 3 stores, 900,000 requests (SET + GET + MIXED), 0 errors.



| Machine | Setup | Throughput (req/s) | Avg latency |

|---|---|---|---|

| Our laptop (Windows, 8 cores) | fast mode, `--processes 5 --concurrency 8` | \*\*75,949\*\* | \*\*0.51 ms\*\* |

| Our laptop (Windows, 8 cores) | fast mode, auto-tuned (4 × 16) | 58,955 | 1.07 ms |

| Our laptop (Windows, 8 cores) | full features, `--processes 2 --concurrency 8` | 46,216 | 0.34 ms |

| 2-core Linux VM | fast mode, 2 × 16 | 103,253 | 0.30 ms |

| 2-core Linux VM | full features, 2 × 16 | 95,253 | 0.32 ms |

| 2-core Linux VM | CA4 v1 (Python asyncio stores + asyncio benchmark), 2 × 16 | 54,555 – 60,096 | 0.51 – 0.56 ms |



On the same Linux VM, the Go stores with the new client gave about 1.7× the throughput of our first

Python version, at about 40% lower latency. Linux is faster than Windows here, because the client

uses `epoll` on Linux and a slower fallback on Windows. Every run is appended to `results/summary.csv`.



\## Design



```

&#x20;benchmark.py  (P processes × C workers, each worker has 1 keep-alive connection per store)

&#x20;     │  key ──SHA-256 ring (CA3 hash\_ring.py)──► owning store, sent directly (one hop, no router)

&#x20;     ├──────────────► store1 :8081  (kvnode)

&#x20;     ├──────────────► store2 :8082  (kvnode)

&#x20;     └──────────────► store3 :8083  (kvnode)

```



\*\*Store node: `kvnode/main.go` (Go, standard library only).\*\* It keeps the same HTTP API as

Assignments 1–3, so the old clients and tests still work:



| Request | Response |

|---|---|

| `GET /<key>` | 200 `{"key","value"}`, or 404 |

| `PUT` or `POST /<key>` with body `{"value": <any JSON>}` | 201 created, or 200 updated |

| `DELETE /<key>` | 200, or 404 |

| `GET /` | health check |

| `GET /admin/keys` | list of keys |



\* \*\*Why Go:\*\* goroutines spread connections over every core, and one compiled binary has no

&#x20; dependencies. The Python v1 store spent most of its time in the interpreter and was limited to one

&#x20; core per node by the GIL.

\* \*\*Small HTTP/1.1 parser\*\* on buffered readers and writers. No framework, keep-alive, buffers reused

&#x20; per connection, so almost no memory allocation per request.

\* \*\*Concurrency:\*\* 256 shards, each a map with its own read/write lock. Requests for different keys

&#x20; rarely contend. Concurrent PUT/DELETE on the same key are serialised by that key's shard lock, so the

&#x20; last writer wins and a value is never torn. Tested with `go test -race`.

\* \*\*Persistence:\*\* every PUT and DELETE is appended to a write-ahead log (`wal-N.log`, with a

&#x20; nanosecond timestamp). Snapshots are fuzzy: the log is switched first, then the shards are copied one

&#x20; at a time while writes continue, then older logs are deleted. On start, the snapshot is loaded and

&#x20; newer logs are replayed. `--fsync` also survives power loss.

\* \*\*Errors:\*\* 400 for bad JSON or a bad key, 404 for a missing key, 405 for a wrong method, 413 for a

&#x20; body over 1 MiB, 500 for a storage failure. Each comes with a JSON error message.



\*\*Benchmark: `benchmark.py` (Python standard library only).\*\* The Python v1 client used asyncio

streams, which cost several coroutine switches per request. The new client runs one `epoll` loop per

process over raw non-blocking sockets, and each process keeps its connections open across all phases.

Processes start each phase together behind a barrier.



\## Challenges and how we solved them



\* \*\*The Python client was the bottleneck.\*\* We replaced asyncio streams with a raw `epoll` loop and

&#x20; used one process per core.

\* \*\*Each Python store was limited to one core by the GIL.\*\* We rewrote the store node in Go, keeping

&#x20; the same API.

\* \*\*Windows ran out of network ports (`WinError 10048`)\*\* because every phase opened new connections

&#x20; and Windows keeps closed ports locked for about 2 minutes. Each client process now reuses its

&#x20; connections across all phases.

\* \*\*Keeping persistence without slowing PUTs.\*\* We used a write-ahead log with batched writes and

&#x20; fuzzy snapshots that don't block writers.



\## Durability demo



```bash

python3 cluster.py start --fresh

python3 benchmark.py --phases set --tag demo        # write 300,000 keys

python3 cluster.py stop \&\& python3 cluster.py start # restart (keeps data)

python3 benchmark.py --phases get --tag demo        # reads every key back: ERROR RATE 0.0 %

python3 cluster.py stop

```



\## Tests



```bash

python3 -m pytest -q          # 20 tests: API + persistence on both stores, end-to-end benchmark checks

cd kvnode \&\& go test -race .  # concurrent same-key writes + snapshots, then exact recovery

```



\## Manifest



| File | Purpose |

|---|---|

| `run\_leaderboard.py` | one command: fresh cluster (fast mode) → auto-tune → full benchmark → stop |

| `benchmark.py` | leaderboard benchmark (modified Coding Assignment 1 script) |

| `tune.py` | sweep of client settings; recommends `--processes` / `--concurrency` |

| `cluster.py` | start / status / stop the stores (all 3 here, or one per machine with `--nodes`) |

| `build.py` | finds the right `kvnode` binary or builds it with Go (`python3 build.py --all`) |

| `kvnode/main.go`, `kvnode/go.mod` | Go store node (source) |

| `kvnode/main\_test.go` | Go tests (concurrency, recovery, request parsing) |

| `kvnode/bin/kvnode-\*` | prebuilt static binaries: Linux and macOS (x86-64, ARM), Windows (x86-64) |

| `fast\_server.py` | CA4 v1 Python asyncio store (fallback: `cluster.py start --python`) |

| `benchmark\_asyncio.py` | CA4 v1 asyncio benchmark (kept for comparison) |

| `tests/` | pytest suites |

| `Dockerfile`, `docker-compose.yaml` | optional Docker setup (multi-stage Go build) |

| `results/` | `summary.csv` (every run of benchmark.py), `tuning.csv` (from tune.py) |

| `../CodingAssignment3/hash\_ring.py` | consistent-hash ring used by the benchmark |



\## Assumptions and limits



\* Keys are 1–256 characters with no `/`. Values are any JSON up to 1 MiB.

\* No replication: if a node is down, its keys return errors. The leaderboard allows some failures, but

&#x20; a fresh cluster gives 0 %.

\* Laptop numbers vary between runs (background apps, battery mode, CPU heat). Run on mains power with

&#x20; other apps closed.

\* Docker works but is slower for the leaderboard, because port forwarding adds a userspace proxy hop.

