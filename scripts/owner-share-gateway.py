from __future__ import annotations

import argparse
import hmac
import http.client
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ALLOWED_EXACT_PATHS = {
    "/health",
    "/api/v1/attachments",
    "/api/v1/drawing-analyses",
    "/api/v1/owner-sessions",
    "/api/v1/owner/model-usage",
}
ALLOWED_PATH_PREFIXES = (
    "/api/v1/trial/",
    "/api/v1/drawing-analysis-tasks/",
    "/api/v1/drawing-analysis-reports/",
)
HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}


def allowed_path(path: str) -> bool:
    return path in ALLOWED_EXACT_PATHS or path.startswith(ALLOWED_PATH_PREFIXES)


class OwnerShareGateway(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "FactoryOwnerShare/1.0"

    def do_GET(self) -> None:  # noqa: N802
        self._proxy()

    def do_HEAD(self) -> None:  # noqa: N802
        self._proxy()

    def do_POST(self) -> None:  # noqa: N802
        self._proxy()

    def do_PUT(self) -> None:  # noqa: N802
        self._proxy()

    def do_PATCH(self) -> None:  # noqa: N802
        self._proxy()

    def do_DELETE(self) -> None:  # noqa: N802
        self._proxy()

    def _proxy(self) -> None:
        gateway_token = os.environ["FACTORY_OWNER_GATEWAY_TOKEN"]
        supplied_token = self.headers.get("X-Factory-Owner-Gateway", "")
        if not hmac.compare_digest(supplied_token, gateway_token):
            self._empty_response(404)
            return

        request_target = urlsplit(self.path)
        if not allowed_path(request_target.path):
            self._empty_response(404)
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        max_body_bytes = int(os.environ.get("FACTORY_OWNER_GATEWAY_MAX_BODY_BYTES", "52428800"))
        if content_length > max_body_bytes:
            self._empty_response(413)
            return
        body = self.rfile.read(content_length) if content_length else None

        upstream_host = os.environ.get("FACTORY_OWNER_GATEWAY_UPSTREAM_HOST", "127.0.0.1")
        upstream_port = int(os.environ.get("FACTORY_OWNER_GATEWAY_UPSTREAM_PORT", "8000"))
        headers = {
            name: value
            for name, value in self.headers.items()
            if name.lower() not in HOP_BY_HOP_HEADERS
            and name.lower() not in {"host", "origin", "x-factory-owner-gateway"}
        }
        headers["Host"] = f"{upstream_host}:{upstream_port}"
        headers["Connection"] = "close"

        connection = http.client.HTTPConnection(upstream_host, upstream_port, timeout=120)
        try:
            target = request_target.path
            if request_target.query:
                target = f"{target}?{request_target.query}"
            connection.request(self.command, target, body=body, headers=headers)
            response = connection.getresponse()
            response_body = response.read()
        except (ConnectionError, OSError, TimeoutError):
            self._empty_response(502)
            return
        finally:
            connection.close()

        self.send_response(response.status)
        for name, value in response.getheaders():
            if name.lower() not in HOP_BY_HOP_HEADERS and name.lower() != "content-length":
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(response_body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(response_body)

    def _empty_response(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        super().log_message(format, *args)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Restricted proxy for a public owner trial.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8020)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    token = os.environ.get("FACTORY_OWNER_GATEWAY_TOKEN", "")
    if len(token) < 32:
        raise SystemExit("FACTORY_OWNER_GATEWAY_TOKEN must contain at least 32 characters.")
    server = ThreadingHTTPServer((args.host, args.port), OwnerShareGateway)
    server.serve_forever()


if __name__ == "__main__":
    main()
