"""DEV STUB for banking-api: answers /health with 200 and logs each request."""
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        ok = self.path == "/health"
        self.send_response(200 if ok else 404)
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}' if ok else b'{"detail":"not found"}')

    def log_message(self, fmt, *args):
        print("stub-api request:", fmt % args, flush=True)


if __name__ == "__main__":
    print("stub-api listening on :8000", flush=True)
    HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
