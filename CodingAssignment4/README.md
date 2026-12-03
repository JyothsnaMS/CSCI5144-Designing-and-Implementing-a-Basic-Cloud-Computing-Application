# Distributed Key-Value Store with Leaderboard

## 1. Project Overview

This project extends the distributed key-value store developed in previous coding assignments by integrating a three-node distributed system.

The system distributes client requests across three key-value store nodes using **consistent hashing**. Each node handles incoming requests asynchronously, allowing multiple operations to be processed concurrently.

The project evaluates the performance of the distributed system using SET, GET, and MIXED workloads. Performance is measured using throughput, latency, and error rate.

## 2. System Architecture

The system consists of three key-value store nodes and a benchmark client.

### Components

- **Store 1:** Runs on port 8081.
- **Store 2:** Runs on port 8082.
- **Store 3:** Runs on port 8083.
- **Benchmark Client:** Generates requests and distributes them across the three nodes using consistent hashing.

### Architecture Diagram

```mermaid
flowchart TD
    A[Benchmark Client] --> B[Consistent Hash Ring]
    B --> C[Store 1 - Port 8081]
    B --> D[Store 2 - Port 8082]
    B --> E[Store 3 - Port 8083]
    C --> F[Persistent Storage]
    D --> G[Persistent Storage]
    E --> H[Persistent Storage]
```

### Consistent Hashing

The benchmark client uses a consistent hashing ring to determine which node should handle each key.

The implementation uses SHA-256 hashing and 100 virtual nodes to distribute keys across the cluster. This allows requests to be routed directly to the appropriate store without requiring a separate central router.

### Asynchronous Processing

The store nodes use Python's `asyncio` to handle requests concurrently.

The existing storage implementation from Coding Assignment 3 is reused to maintain the key-value store's storage and persistence functionality.

## 3. Technologies Used

- Python 3
- asyncio for asynchronous request handling
- SHA-256 for consistent hashing
- HTTP for client-server communication
- Docker and Docker Compose for containerization
- Pytest for testing

## 4. Project Structure

```text
CodingAssignment4/
│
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

### Important Files

| File | Description |
|---|---|
| `fast_server.py` | Implements the asynchronous key-value store server |
| `cluster.py` | Starts, stops, and monitors the three-node cluster |
| `benchmark.py` | Generates benchmark workloads and measures performance |
| `tune.py` | Evaluates different benchmark configurations |
| `run_leaderboard.py` | Runs the leaderboard workflow |
| `Dockerfile` | Defines the Docker image |
| `docker-compose.yaml` | Defines the three-node Docker deployment |
| `tests/` | Contains automated tests |
| `results/` | Stores benchmark and tuning results |

## 5. Setup and Installation

### Prerequisites

- Python 3.11 or later
- Git
- Docker Desktop (optional, for Docker deployment)

The project reuses the storage implementation from Coding Assignment 3.

Clone the repository:

```bash
git clone https://github.com/JyothsnaMS/CSCI5144-Designing-and-Implementing-a-Basic-Cloud-Computing-Application.git
```

Navigate to the project directory:

```bash
cd CSCI5144-Designing-and-Implementing-a-Basic-Cloud-Computing-Application/CodingAssignment4
```

### Python Environment

Create a virtual environment:

```bash
python -m venv .venv
```

Activate it on Windows:

```powershell
.venv\Scripts\Activate.ps1
```

Activate it on macOS/Linux:

```bash
source .venv/bin/activate
```

Install any required dependencies according to the project imports. The benchmark and server implementation are designed to minimize external dependencies; Pytest is required for running the tests.

```bash
python -m pip install pytest
```

## 6. Running the Application

### Starting the Three-Node Cluster

From the `CodingAssignment4` directory, run:

```bash
python cluster.py start --fresh
```

This starts all three store nodes.

### Checking Cluster Status

```bash
python cluster.py status
```

The command displays the status of each node.

### Stopping the Cluster

```bash
python cluster.py stop
```

### Running with Docker (Optional)

From the repository root, start the Docker cluster:

```bash
docker compose -f CodingAssignment4/docker-compose.yaml up -d --build --wait
```

Run the benchmark inside the Docker network:

```bash
docker compose -f CodingAssignment4/docker-compose.yaml run --rm bench
```

Stop the containers:

```bash
docker compose -f CodingAssignment4/docker-compose.yaml down
```

To remove the associated data volumes as well:

```bash
docker compose -f CodingAssignment4/docker-compose.yaml down -v
```

## 7. Benchmarking

The benchmark evaluates the distributed key-value store using three workloads.

### Workloads

**SET**
- Inserts key-value pairs into the distributed store.
- Measures the performance of write operations.

**GET**
- Retrieves previously stored key-value pairs.
- Validates returned values to ensure data correctness.

**MIXED**
- Combines GET requests and update operations.
- Simulates a workload involving both reads and writes.

### Performance Metrics

The benchmark reports the following metrics:

| Metric | Description |
|---|---|
| Throughput | Number of operations completed per second |
| Average Latency | Average time taken to complete an operation |
| P50 | Median request latency |
| P95 | Latency below which 95% of requests complete |
| P99 | Latency below which 99% of requests complete |
| Error Rate | Percentage of failed requests |
| Value Mismatches | Number of GET operations returning incorrect values |

### Final Benchmark Configuration

The final benchmark used the following configuration:

| Parameter | Value |
|---|---:|
| Number of Nodes | 3 |
| Client Processes | 3 |
| Concurrency per Process | 4 |
| Operations per Workload | 50,000 |
| Value Size | 100 bytes |
| Workloads | SET, GET, MIXED |

Each complete benchmark run processed 150,000 requests across the three workloads.

### Running the Benchmark

Start the cluster in one terminal:

```bash
python cluster.py start --fresh
```

Open another terminal in the `CodingAssignment4` directory and run:

```bash
python benchmark.py --ops 50000 --concurrency 4 --processes 3 --label final
```

The benchmark results are saved in:

```text
results/summary.csv
```

## 8. Performance Tuning

The `tune.py` script was used to experiment with different combinations of client processes and concurrency levels.

The objective was to identify a configuration that provides good throughput without significantly increasing request latency.

### Tuning Methodology

- Tested different numbers of client processes.
- Tested different concurrency levels per process.
- Ran each configuration multiple times.
- Used the median performance across repetitions for comparison.
- Compared throughput and average latency to select the final configuration.

### Tuning Results

The following results were obtained using 10,000 operations per workload and three repetitions per configuration.

| Processes | Concurrency | Throughput (ops/sec) | Average Latency (ms) |
|---:|---:|---:|---:|
| 2 | 4 | 14,395.4 | 0.533 |
| 2 | 8 | 16,825.6 | 0.918 |
| 3 | 4 | 18,061.4 | 0.647 |
| 3 | 8 | 18,820.6 | 1.247 |

### Configuration Selection

The highest throughput was achieved with 3 processes and concurrency 8.

However, increasing concurrency from 4 to 8 provided only a modest throughput improvement while increasing average latency considerably.

Therefore, **3 processes with concurrency 4** was selected for the final benchmark as a balance between throughput and latency.

The tuning results are stored in:

```text
results/tuning.csv
```

## 9. Final Benchmark Results

The final configuration was evaluated across three complete benchmark runs.

Each run processed:
- 50,000 SET operations
- 50,000 GET operations
- 50,000 MIXED operations

This resulted in 150,000 requests per run.

The median of the three final runs is reported below.

### Overall Performance

| Metric | Median Result |
|---|---:|
| Total Requests per Run | 150,000 |
| Overall Throughput | 17,389.3 requests/sec |
| Average Latency | 0.679 ms |
| Error Rate | 0% |
| Value Mismatches | 0 |

All three final runs completed with zero request errors and zero value mismatches.

### Workload Performance

The following table shows the results from the second final benchmark run.

| Workload | Throughput (ops/sec) | Average Latency (ms) |
|---|---:|---:|
| SET | 13,921.0 | 0.853 |
| GET | 21,039.7 | 0.556 |
| MIXED | 18,811.8 | 0.629 |

GET operations achieved the highest throughput and lowest average latency among the three workloads in this run.

### Performance Analysis

The benchmark demonstrates that the three-node distributed key-value store can handle concurrent SET, GET, and MIXED workloads.

The system achieved a median throughput of 17,389.3 requests per second with an average latency of 0.679 ms and no recorded errors or incorrect GET results across the three final runs.

These measurements represent the performance observed in our local test environment. Results may vary depending on hardware and system load.

## 10. Testing

The project includes automated tests for the asynchronous server implementation.

Run the tests from the `CodingAssignment4` directory:

```bash
python -m pytest
```

The tests are located in:

```text
tests/test_fast_server.py
```

They help verify the server's expected behaviour and request handling.

## 11. Data Persistence and Recovery

The project reuses the storage implementation from Coding Assignment 3.

The storage layer retains its existing persistence and recovery mechanisms, including the write-ahead log (WAL) and snapshots.

Each store node maintains its own data directory. In Docker deployment, separate persistent volumes are configured for the three nodes.

This allows the storage data to remain available across container restarts, provided the associated volumes are retained.

## 12. Limitations and Future Improvements

Possible areas for future improvement include:

- Testing the system with larger workloads and more nodes.
- Evaluating performance under different network conditions.
- Improving load distribution across nodes.
- Exploring fault tolerance and node failure scenarios.
- Comparing performance across different hardware configurations.

## 13. Conclusion

This assignment demonstrates the implementation and evaluation of a distributed key-value store using three asynchronous nodes and client-side consistent hashing.

The benchmark and tuning experiments helped identify a suitable client configuration for balancing throughput and latency.

The final benchmark achieved a median throughput of 17,389.3 requests per second, an average latency of 0.679 ms, and a 0% error rate across three runs.

The project demonstrates how consistent hashing and asynchronous processing can be used to build and evaluate a distributed key-value storage system.
