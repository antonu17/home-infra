"""Mock of the Tracker API and the collector API for test_templates.py.

The test copies one JSON file per endpoint into /mock. Each file holds the
HTTP code, the body and an optional content type.
"""
import http.server
import json
import pathlib
import threading
import time

D = pathlib.Path("/mock")


def load(name):
    for _ in range(10):
        try:
            return json.loads((D / f"{name}.json").read_text())
        except ValueError:
            time.sleep(0.1)
    raise ValueError(name)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        name = "traffic" if self.path.startswith("/v1") else ("completed" if "completed" in self.path else "latest")
        spec = load(name)
        body = spec["body"] if isinstance(spec["body"], str) else json.dumps(spec["body"])
        data = body.encode()
        with open(D / "requests.log", "a") as log:
            log.write(f"{name} {self.headers.get('Authorization')}\n")
        self.send_response(spec["code"])
        self.send_header("Content-Type", spec.get("type", "application/json"))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


for port in (80, 8080):
    threading.Thread(target=http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever).start()
