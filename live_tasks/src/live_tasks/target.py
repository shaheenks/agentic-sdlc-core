"""The target service of the operations live tasks (DEC-0032): `/` and `/healthz` answer 200, `/fail` answers 500, so
the nightly burst opens a real 5xx alert and a new revision a real deployment check. It holds nothing and calls
nothing."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 (http.server's name)
        status, body = (500, b"failing on purpose\n") if self.path.startswith("/fail") else (200, b"ok\n")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:  # noqa: A002 (http.server's name)
        pass  # Cloud Run logs each request already


def serve(port: int) -> None:
    ThreadingHTTPServer(("", port), Handler).serve_forever()
