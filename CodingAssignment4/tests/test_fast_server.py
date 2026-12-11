import http.client
import json
import os
import socket
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


sys.path.insert(0, HERE)
from build import find_kvnode

SERVER = "python"


@pytest.fixture(autouse=True, params=["python", "go"])
def server_kind(request):
    global SERVER
    if request.param == "go" and not find_kvnode():
        pytest.skip("kvnode binary not available")
    SERVER = request.param
    yield request.param


def start_store(port, data_dir):
    if SERVER == "go":
        cmd = [find_kvnode()]
    else:
        cmd = [sys.executable, os.path.join(HERE, "fast_server.py")]
    proc = subprocess.Popen(cmd + ["--port", str(port), "--data-dir", str(data_dir), "--node-id", "test"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError("store did not start")


@pytest.fixture
def store(tmp_path):
    port = free_port()
    proc = start_store(port, tmp_path / "data")
    yield port, tmp_path / "data"
    proc.terminate()
    proc.wait(timeout=10)


def call(port, method, path, body=None, conn=None):
    c = conn or http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Type": "application/json"} if body is not None else {}
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
    r = c.getresponse()
    data = json.loads(r.read())
    if conn is None:
        c.close()
    return r.status, data


def test_health(store):
    port, _ = store
    status, data = call(port, "GET", "/")
    assert status == 200 and data["status"] == "running" and data["node"] == "test"


def test_put_get_update_delete(store):
    port, _ = store
    assert call(port, "PUT", "/a", {"value": "one"})[0] == 201
    assert call(port, "GET", "/a") == (200, {"key": "a", "value": "one"})
    assert call(port, "POST", "/a", {"value": {"n": 2}})[0] == 200
    assert call(port, "GET", "/a")[1]["value"] == {"n": 2}
    assert call(port, "DELETE", "/a")[0] == 200
    assert call(port, "GET", "/a")[0] == 404
    assert call(port, "DELETE", "/a")[0] == 404


def test_bad_requests(store):
    port, _ = store
    assert call(port, "PUT", "/a", {"no_value": 1})[0] == 400
    assert call(port, "PUT", "/" + "k" * 300, {"value": 1})[0] == 400
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("PUT", "/a", body="not json", headers={"Content-Type": "application/json"})
    assert c.getresponse().status == 400


def test_url_encoded_key(store):
    port, _ = store
    assert call(port, "PUT", "/hello%20world", {"value": 1})[0] == 201
    assert call(port, "GET", "/admin/keys")[1]["keys"] == ["hello world"]


def test_many_requests_on_one_keep_alive_connection(store):
    port, _ = store
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    for i in range(200):
        assert call(port, "PUT", f"/k{i}", {"value": i}, conn=conn)[0] == 201
    for i in range(200):
        assert call(port, "GET", f"/k{i}", conn=conn)[1]["value"] == i
    conn.close()


def test_request_split_into_pieces_and_pipelined(store):
    port, _ = store
    body = b'{"value": "x"}'
    req = (b"PUT /p HTTP/1.1\r\nHost: t\r\nContent-Length: %d\r\n\r\n" % len(body)) + body
    s = socket.create_connection(("127.0.0.1", port))
    for i in range(0, len(req), 7):
        s.sendall(req[i:i + 7])
        time.sleep(0.01)
    get = b"GET /p HTTP/1.1\r\nHost: t\r\n\r\n"
    s.sendall(get + get)
    data = b""
    deadline = time.time() + 5
    while data.count(b"HTTP/1.1") < 3 and time.time() < deadline:
        data += s.recv(65536)
    s.close()
    assert data.count(b"HTTP/1.1 201") == 1 and data.count(b"HTTP/1.1 200") == 2


def test_data_survives_restart(tmp_path):
    port = free_port()
    proc = start_store(port, tmp_path / "data")
    call(port, "PUT", "/keep", {"value": "me"})
    proc.terminate()
    proc.wait(timeout=10)
    proc = start_store(port, tmp_path / "data")
    try:
        assert call(port, "GET", "/keep")[1]["value"] == "me"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_data_survives_kill(tmp_path):
    port = free_port()
    proc = start_store(port, tmp_path / "data")
    call(port, "PUT", "/crash", {"value": "safe"})
    proc.kill()
    proc.wait(timeout=10)
    proc = start_store(port, tmp_path / "data")
    try:
        assert call(port, "GET", "/crash")[1]["value"] == "safe"
    finally:
        proc.terminate()
        proc.wait(timeout=10)