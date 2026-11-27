"""Minimal stand-in for the Supervisor API used by the end-to-end test.

Answers every request with {"result": "ok"} and appends "METHOD PATH" to
/log/requests.log so the test can assert restarts and reloads.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        with open("/log/requests.log", "a", encoding="utf-8") as log:
            log.write(f"{self.command} {self.path}\n")
        body = b'{"result": "ok", "data": {}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _answer
    do_POST = _answer


HTTPServer(("0.0.0.0", 80), Handler).serve_forever()
