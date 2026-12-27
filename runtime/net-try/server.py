#!/usr/bin/env python3
"""server.py PORT LOG.jsonl: the server that NetTry and Shelf ask, on 127.0.0.1 (and the same on PORT + 1). It writes down every request that reached it (method, address, status, size and
checksum of both bodies), so that what the phone says about its calls can be held against a list that is not the phone's. net_try.py keeps the list in memory instead."""

import hashlib
import http.server
import json
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit


def checksum(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()[:16]


def answer(path: str, query: dict[str, str]) -> bytes:
    """the bytes the server gives for an address: the same ones each time"""
    if path == "/list":
        return json.dumps({"items": [{"id": n, "name": f"Item {n}", "detail": f"From the server, row {n}"} for n in range(1, 6)]}).encode()
    if path == "/web":
        return b"<!doctype html><meta name=viewport content='width=device-width'><p>From the server</p>"
    size = int(query.get("size", 700))
    return ((path.encode() + b" 0123456789\n") * (size // 8 + 1))[:size]


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    wbufsize = -1  # headers and body in one piece: without it each answer waits 40 ms
    disable_nagle_algorithm = True
    out = None  # an open file for the list, or
    rows: "list[dict] | None" = None  # the list itself
    lock = threading.Lock()

    def sent(self) -> bytes:
        if self.headers.get("Transfer-Encoding") == "chunked":
            got = b""
            while size := int(self.rfile.readline(), 16):
                got += self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
            return got
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def note(self, row: dict) -> None:
        with self.lock:
            if self.rows is not None:
                self.rows.append(row)
            if self.out is not None:
                print(json.dumps(row), file=self.out, flush=True)

    def any(self) -> None:
        got, at = self.sent(), time.time()
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        status, body = int(query.get("status", 200)), answer(url.path, query)
        if "to" in query:
            status, body = 302, b""
        row = {"method": self.command, "path": self.path, "status": status, "sent": len(got), "sent_sum": checksum(got), "size": len(body),
               "sum": checksum(body), "at": at, "auth": bool(self.headers.get("Authorization"))}
        if url.path == "/hangup":
            self.note(row | {"status": None, "size": 0, "sum": checksum(b"")})
            self.close_connection = True
            self.connection.shutdown(2)
            return
        time.sleep(float(query.get("wait", 0)))
        try:
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Type", "application/json" if url.path == "/list" else "text/html" if url.path == "/web" else "text/plain")
            self.send_header("X-Try", "server")
            self.send_header("Set-Cookie", "session=made-up-cookie")
            if url.path == "/cached":
                self.send_header("Cache-Control", "max-age=600")
            if "to" in query:
                self.send_header("Location", query["to"])
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
        except OSError:
            row["gone"] = True
        self.note(row)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = any

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 (the base class names it)
        pass


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        """an app that ends, or gives up on a call, leaves its connection: no fault of the server's"""
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


if __name__ == "__main__":
    port = int(sys.argv[1])
    with open(sys.argv[2], "a", encoding="utf-8") as Handler.out:
        threading.Thread(target=Server(("127.0.0.1", port + 1), Handler).serve_forever, daemon=True).start()
        Server(("127.0.0.1", port), Handler).serve_forever()
