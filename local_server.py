"""Local dev HTTP server running the exact same Lambda Function URL router."""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from fog_mode.indian_rail import IndianRailClient
from fog_mode.notifier import LocalLogNotifier
from fog_mode.store import LocalJsonStore
from lambdas.api_handler import FogModeRouter


def create_router() -> FogModeRouter:
    return FogModeRouter(
        store=LocalJsonStore(),
        notifier=LocalLogNotifier(),
        rail_client=IndianRailClient(),
        seed_demo=True,
    )


def make_handler(router: FogModeRouter) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, method: str) -> None:
            parsed = urlparse(self.path)
            query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
            length = int(self.headers.get("Content-Length", "0") or 0)
            body: dict[str, Any] = {}
            if length > 0:
                raw = self.rfile.read(length).decode("utf-8")
                try:
                    body = json.loads(raw) if raw.strip() else {}
                except json.JSONDecodeError:
                    self._write(400, {"error": "Invalid JSON"}, "application/json; charset=utf-8")
                    return

            status, payload, ctype = router.dispatch(method, parsed.path, body=body, query=query)
            self._write(status, payload, ctype)

        def _write(self, status: int, payload: Any, ctype: str) -> None:
            raw = payload if isinstance(payload, str) else json.dumps(payload)
            encoded = raw.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,DELETE,OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            self._send("GET")

        def do_POST(self) -> None:
            self._send("POST")

        def do_DELETE(self) -> None:
            self._send("DELETE")

        def do_OPTIONS(self) -> None:
            self._send("OPTIONS")

        def log_message(self, format: str, *args: Any) -> None:
            return

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Fog Mode local dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5050)
    args = parser.parse_args()

    router = create_router()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(router))
    print(f"Fog Mode (India) running at http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
