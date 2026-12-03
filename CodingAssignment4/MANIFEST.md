# Coding Assignment 4 – Manifest

## Project
Distributed Key-Value Store with Leaderboard

## Description
This submission contains the implementation and evaluation of a three-node distributed key-value store using asynchronous request handling and client-side consistent hashing.

## Directory Structure

```text
CodingAssignment4/
│
├── README.md
├── MANIFEST.md
├── benchmark.py
├── cluster.py
├── fast_server.py
├── run_leaderboard.py
├── tune.py
├── Dockerfile
├── docker-compose.yaml
├── pytest.ini
├── .gitignore
│
├── tests/
│   └── test_fast_server.py
│
├── results/
│   ├── summary.csv
│   └── tuning.csv
│
├── data/
└── logs/
```

## File Descriptions

| File | Description |
|---|---|
| README.md | Project overview, architecture, setup, execution, and benchmark documentation |
| MANIFEST.md | Submission manifest and file descriptions |
| fast_server.py | Asynchronous key-value store server |
| cluster.py | Three-node cluster management |
| benchmark.py | Benchmark workload generation and performance measurement |
| tune.py | Benchmark configuration tuning |
| run_leaderboard.py | Leaderboard execution script |
| Dockerfile | Docker image configuration |
| docker-compose.yaml | Three-node Docker deployment configuration |
| pytest.ini | Pytest configuration |
| tests/test_fast_server.py | Automated server tests |
| results/summary.csv | Benchmark results |
| results/tuning.csv | Performance tuning results |

## Benchmark Configuration

- Number of nodes: 3
- Client processes: 3
- Concurrency per process: 4
- Operations per workload: 50,000
- Value size: 100 bytes
- Workloads: SET, GET, MIXED

## Final Benchmark Results

| Metric | Result |
|---|---:|
| Median throughput | 17,389.3 requests/sec |
| Median average latency | 0.679 ms |
| Error rate | 0% |
| Value mismatches | 0 |

## Testing

Automated tests were executed using:

```bash
python -m pytest -v
```

**Test result:** 8 passed.

## Submission Notes

The project includes the source code, automated tests, benchmark results, tuning results, Docker configuration, and documentation required for the assignment.