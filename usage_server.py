#!/usr/bin/env python3
"""Local HTTP endpoint for the Codex usage dashboard and MCP App."""

from __future__ import annotations

import argparse
import json
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import usage
from usage_dashboard import build_dashboard_html

DEFAULT_PORT = 41438


class Handler(BaseHTTPRequestHandler):
    server_version = "CodexUsage/1.0"

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        thread_id = (query.get("thread_id") or [None])[0]
        if parsed.path == "/health":
            self._send(200, b'{"ok":true}', "application/json; charset=utf-8")
            return
        if parsed.path == "/usage.json":
            snapshot = usage.usage_snapshot(thread_id)
            body = json.dumps(snapshot, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if parsed.path in ("/", "/dashboard"):
            snapshot = usage.cached_snapshot(thread_id)
            html = build_dashboard_html(snapshot).encode("utf-8")
            self._send(200, html, "text/html; charset=utf-8")
            return
        self._send(404, b'{"error":"not found"}', "application/json; charset=utf-8")

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        print("%s - %s" % (self.address_string(), format % args), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    print(f"Usage server listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
