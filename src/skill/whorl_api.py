#!/usr/bin/env python3
import json
from http.server import HTTPServer, BaseHTTPRequestHandler

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok", "engine": "whorl-v1"}).encode())

if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", 8765), HealthHandler)
    server.serve_forever()
