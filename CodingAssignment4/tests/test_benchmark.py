import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from build import find_kvnode

pytestmark = pytest.mark.skipif(not find_kvnode(), reason="kvnode binary not available")
LINE = re.compile(r"THROUGHPUT ([\d.]+) requests/s \| AVERAGE LATENCY ([\d.]+) ms \| ERROR RATE ([\d.]+) %")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def cluster(tmp_path):
    ports = [free_port() for _ in range(3)]
    procs = [subprocess.Popen([find_kvnode(), "--port", str(p), "--node-id", f"s{i}",
                               "--data-dir", str(tmp_path / f"s{i}")],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
             for i, p in enumerate(ports)]
    for p in ports:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", p), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
    yield ports, tmp_path
    for proc in procs:
        proc.terminate()
        proc.wait(timeout=10)


def bench(ports, out_dir, *extra):
    urls = ",".join(f"http://127.0.0.1:{p}" for p in ports)
    out = subprocess.run([sys.executable, os.path.join(HERE, "benchmark.py"), "--urls", urls,
                          "--quiet", "--out-dir", str(out_dir), *extra],
                         capture_output=True, text=True, timeout=120)
    m = LINE.search(out.stdout)
    assert m, out.stdout + out.stderr
    return float(m.group(1)), float(m.group(2)), float(m.group(3))


def test_all_phases_no_errors(cluster):
    ports, tmp = cluster
    tput, lat, err = bench(ports, tmp, "--ops", "6000", "--processes", "2", "--concurrency", "4",
                           "--phases", "set,get,mixed,get,delete")
    assert tput > 0 and lat > 0 and err == 0.0


def test_keys_are_spread_over_all_three_stores(cluster):
    ports, tmp = cluster
    bench(ports, tmp, "--ops", "3000", "--processes", "1", "--phases", "set")
    counts = []
    for p in ports:
        c = http.client.HTTPConnection("127.0.0.1", p, timeout=5)
        c.request("GET", "/")
        counts.append(json.loads(c.getresponse().read())["keys"])
    assert sum(counts) == 3000 and min(counts) > 600


def test_wrong_value_is_counted_as_error(cluster):
    ports, tmp = cluster
    bench(ports, tmp, "--ops", "300", "--processes", "1", "--phases", "set", "--tag", "t")
    for p in ports:
        c = http.client.HTTPConnection("127.0.0.1", p, timeout=5)
        c.request("GET", "/t-00000007")
        r = c.getresponse()
        r.read()
        if r.status == 200:
            c.request("PUT", "/t-00000007", body=json.dumps({"value": "wrong"}))
            c.getresponse().read()
    _, _, err = bench(ports, tmp, "--ops", "300", "--processes", "1", "--phases", "get", "--tag", "t")
    assert abs(err - 100 / 300) < 1e-3


def test_missing_store_reports_errors_not_crash(cluster):
    ports, tmp = cluster
    out = subprocess.run([sys.executable, os.path.join(HERE, "benchmark.py"), "--quiet",
                          "--urls", f"http://127.0.0.1:{ports[0]},http://127.0.0.1:{free_port()}"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode != 0 and "Cannot reach" in out.stderr