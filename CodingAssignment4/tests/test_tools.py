import csv
import json
import os
import socket
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import benchmark  # noqa: E402
import cluster  # noqa: E402
import tune  # noqa: E402


def test_tuning_never_tries_32_in_flight():
    procs, conc = tune.default_grid()
    assert conc == [8, 16] and procs and all(p >= 1 for p in procs)


def test_pick_best_prefers_throughput_then_latency():
    table = [{"processes": 2, "concurrency": 8, "throughput_ops_s": 1000, "avg_ms": 0.5},
             {"processes": 4, "concurrency": 16, "throughput_ops_s": 1200, "avg_ms": 2.0},
             {"processes": 5, "concurrency": 8, "throughput_ops_s": 1195, "avg_ms": 0.6}]
    assert tune.pick_best(table)["processes"] == 5          # within 1% of the best, lower latency
    table[2]["throughput_ops_s"] = 1100
    assert tune.pick_best(table)["processes"] == 4          # throughput wins otherwise
    with pytest.raises(RuntimeError):
        tune.pick_best([])


def test_results_csv_with_old_header_is_upgraded(tmp_path):
    path = tmp_path / "summary.csv"
    old = [f for f in benchmark.CSV_FIELDS if f != "cpus"]
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(old)
        w.writerow(["t0", "old", "100"] + ["1"] * (len(old) - 3))
    row = dict.fromkeys(benchmark.CSV_FIELDS, "2")
    benchmark.save_rows(str(path), [row])
    rows = list(csv.DictReader(open(path)))
    assert list(rows[0]) == benchmark.CSV_FIELDS
    assert rows[0]["label"] == "old" and rows[0]["ops"] == "100" and rows[0]["cpus"] == ""
    assert rows[1]["cpus"] == "2"


def test_port_checks():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        busy = s.getsockname()[1]
        assert not cluster.port_free(busy)
    assert cluster.parse_ports("1,2,3") == [1, 2, 3]
    for bad in ("1,2", "1,1,2", "a,b,c", "0,1,2"):
        with pytest.raises(SystemExit):
            cluster.parse_ports(bad)


def test_old_pid_file_format_is_read(tmp_path, monkeypatch):
    path = tmp_path / "cluster.pids"
    path.write_text(json.dumps({"store1": 11, "store2": 12, "store3": 13}))
    monkeypatch.setattr(cluster, "PID_FILE", str(path))
    assert cluster.read_pids() == {"store1": (11, 8081), "store2": (12, 8082), "store3": (13, 8083)}
    path.write_text(json.dumps({"store1": {"pid": 5, "port": 9001}}))
    assert cluster.read_pids() == {"store1": (5, 9001)}
