"""Fast key-value store node for Coding Assignment 4.

Same HTTP API as the Coding Assignment 3 store (server.py):
  GET    /<key>        -> 200 {"key", "value"}   or 404
  PUT    /<key>        -> 201 created / 200 updated   body: {"value": ...}
  POST   /<key>        -> same as PUT
  DELETE /<key>        -> 200 {"key", "deleted": true}   or 404
  GET    /             -> 200 health: {"status", "node", "keys"}
  GET    /admin/keys   -> 200 {"node", "count", "keys"}

Why it is fast: instead of Flask + Waitress (a thread pool and a full web framework), it uses
Python's built-in asyncio with one small HTTP/1.1 parser. One event loop serves every connection,
connections stay open (keep-alive), and there is no per-request log line written to disk.
Storage, the write-ahead log and snapshots are unchanged: they come from store.py.

Only the Python standard library is needed.

Run:  python3 fast_server.py --port 8081 --data-dir data/store1 --node-id store1
"""
import argparse
import asyncio
import json
import logging
import os
import signal
import sys
from urllib.parse import unquote

# Reuse the Coding Assignment 3 storage code instead of copying it into this folder.
CA3_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "CodingAssignment3")
sys.path.insert(0, os.path.abspath(CA3_DIR))

from store import KVStore  # noqa: E402  (CodingAssignment3/store.py)

MAX_KEY_LENGTH = 256
MAX_BODY_SIZE = 1024 * 1024          # 1 MiB, same limit as Coding Assignment 3
MAX_HEADER_SIZE = 16 * 1024

REASONS = {200: "OK", 201: "Created", 400: "Bad Request", 404: "Not Found",
           405: "Method Not Allowed", 413: "Payload Too Large", 500: "Internal Server Error"}

log = logging.getLogger("kvstore.fast")


def http_response(status, payload, keep_alive=True):
    """Build one complete HTTP/1.1 response as bytes."""
    body = json.dumps(payload).encode()
    connection = "" if keep_alive else "Connection: close\r\n"
    head = (f"HTTP/1.1 {status} {REASONS[status]}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"{connection}\r\n")
    return head.encode() + body


def error(status, message):
    return status, {"error": REASONS[status], "message": message}


class KVProtocol(asyncio.Protocol):
    """One object per client connection. asyncio calls data_received() whenever bytes arrive."""

    def __init__(self, kv, node_id):
        self.kv = kv
        self.node_id = node_id
        self.buffer = b""
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def data_received(self, data):
        self.buffer += data
        # A client may send several requests back to back, or one request in pieces.
        # Handle every complete request in the buffer, keep any partial one for later.
        while True:
            header_end = self.buffer.find(b"\r\n\r\n")
            if header_end < 0:
                if len(self.buffer) > MAX_HEADER_SIZE:
                    self.send(*error(400, "Request headers too large."), keep_alive=False)
                return
            try:
                lines = self.buffer[:header_end].decode("latin-1").split("\r\n")
                method, target, version = lines[0].split(" ", 2)
                headers = {}
                for line in lines[1:]:
                    name, _, value = line.partition(":")
                    headers[name.strip().lower()] = value.strip()
                length = int(headers.get("content-length", "0"))
            except ValueError:
                self.send(*error(400, "Malformed HTTP request."), keep_alive=False)
                return
            if "chunked" in headers.get("transfer-encoding", "").lower():
                self.send(*error(400, "Chunked bodies are not supported; send Content-Length."),
                          keep_alive=False)
                return
            if length > MAX_BODY_SIZE:
                self.send(*error(413, "Request body is larger than 1 MiB."), keep_alive=False)
                return
            body_start = header_end + 4
            if len(self.buffer) < body_start + length:
                if headers.get("expect", "").lower() == "100-continue" and not self.buffer[body_start:]:
                    self.transport.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                return                                    # wait for the rest of the body
            body = self.buffer[body_start:body_start + length]
            self.buffer = self.buffer[body_start + length:]

            keep_alive = (headers.get("connection", "").lower() != "close"
                          and version.upper() != "HTTP/1.0")
            try:
                status, payload = self.handle(method.upper(), target, body)
            except Exception:                              # never let one request kill the server
                log.exception("Unexpected error for %s %s", method, target)
                status, payload = error(500, "An unexpected error occurred.")
            self.send(status, payload, keep_alive)
            if not keep_alive:
                return

    def send(self, status, payload, keep_alive=True):
        self.transport.write(http_response(status, payload, keep_alive))
        if not keep_alive:
            self.transport.close()

    def handle(self, method, target, body):
        path = unquote(target.split("?", 1)[0])
        kv = self.kv

        if path == "/":
            if method != "GET":
                return error(405, "Use GET on /.")
            return 200, {"status": "running", "node": self.node_id, "keys": len(kv)}
        if path == "/admin/keys":
            keys = sorted(kv.keys())
            return 200, {"node": self.node_id, "count": len(keys), "keys": keys}

        key = path[1:]
        if not key or len(key) > MAX_KEY_LENGTH or "/" in key:
            return error(400, f"Key must be between 1 and {MAX_KEY_LENGTH} characters, with no '/'.")

        if method == "GET":
            found, value = kv.get(key)
            if not found:
                return error(404, f"Key '{key}' does not exist.")
            return 200, {"key": key, "value": value}

        if method in ("PUT", "POST"):
            try:
                data = json.loads(body)
            except ValueError:
                return error(400, "Request body must be JSON.")
            if not isinstance(data, dict) or "value" not in data:
                return error(400, "Request body must be a JSON object containing 'value'.")
            try:
                updated = kv.put(key, data["value"])
            except OSError:
                log.exception("Storage write failed for key %r", key)
                return error(500, "The value could not be saved.")
            return (200 if updated else 201), {"key": key, "operation": "updated" if updated else "created"}

        if method == "DELETE":
            if not kv.delete(key):
                return error(404, f"Key '{key}' does not exist.")
            return 200, {"key": key, "deleted": True}

        return error(405, f"Method {method} is not supported.")


async def serve(host, port, kv, node_id):
    loop = asyncio.get_running_loop()
    server = await loop.create_server(lambda: KVProtocol(kv, node_id), host, port, backlog=1024)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):          # Ctrl+C and `docker stop`
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):      # Windows: Ctrl+C still raises KeyboardInterrupt
            pass
    log.info("%s listening on %s:%d (%d keys loaded)", node_id, host, port, len(kv))
    async with server:
        await stop.wait()
    log.info("%s shutting down", node_id)


def main():
    parser = argparse.ArgumentParser(description="Fast key-value store node")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--snapshot-interval", type=float, default=30.0)
    parser.add_argument("--fsync", action="store_true", help="fsync every write (slower, safer)")
    parser.add_argument("--node-id", default=None)
    args = parser.parse_args()
    node_id = args.node_id or f"store-{args.port}"

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.makedirs(args.data_dir, exist_ok=True)
    kv = KVStore(data_dir=args.data_dir, snapshot_interval=args.snapshot_interval, fsync=args.fsync)
    try:
        asyncio.run(serve(args.host, args.port, kv, node_id))
    except KeyboardInterrupt:
        pass
    finally:
        kv.close()                                       # final snapshot, close the log


if __name__ == "__main__":
    main()
