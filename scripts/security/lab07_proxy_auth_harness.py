#!/usr/bin/env python3
"""Loopback-only network regression harness for Requests CVE-2023-32681.

The harness starts a local HTTP CONNECT proxy and a local HTTPS origin. It uses
synthetic proxy credentials, a temporary self-signed certificate, and redirects
from 127.0.0.1 to localhost. It never accepts non-loopback CONNECT destinations.
"""
from __future__ import annotations

import argparse
import http.server
import json
import queue
import select
import socket
import socketserver
import ssl
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
import urllib3


ORIGIN_HOSTS = {"127.0.0.1", "localhost"}
PROXY_USERNAME = "lab-proxy-user"
PROXY_PASSWORD = "synthetic-only-password"


class OriginHandler(http.server.BaseHTTPRequestHandler):
    server_version = "Lab07Origin/1.0"

    def do_GET(self):
        self.server.observed.append({
            "path": self.path,
            "proxy_authorization": self.headers.get("Proxy-Authorization"),
            "host": self.headers.get("Host"),
        })
        if self.path == "/start":
            self.send_response(302)
            self.send_header(
                "Location",
                f"https://localhost:{self.server.server_port}/sink",
            )
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/sink":
            body = b"LAB07_LOOPBACK_ORIGIN_OK"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)

    def log_message(self, _format, *_args):
        return


class LoopbackProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_CONNECT(self):
        host, separator, raw_port = self.path.rpartition(":")
        if not separator or host.strip("[]") not in ORIGIN_HOSTS:
            self.send_error(403, "Only loopback origin hosts are permitted")
            return
        try:
            port = int(raw_port)
        except ValueError:
            self.send_error(400, "Invalid destination port")
            return
        if port != self.server.origin_port:
            self.send_error(403, "Only the local test origin port is permitted")
            return

        self.server.proxy_auth_headers.append(
            self.headers.get("Proxy-Authorization")
        )
        upstream = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.send_response(200, "Connection Established")
        self.end_headers()
        self.wfile.flush()
        self.connection.setblocking(False)
        upstream.setblocking(False)
        sockets = (self.connection, upstream)
        try:
            while True:
                readable, _, exceptional = select.select(sockets, [], sockets, 5)
                if exceptional or not readable:
                    break
                closed = False
                for source in readable:
                    try:
                        chunk = source.recv(65536)
                    except OSError:
                        closed = True
                        break
                    if not chunk:
                        closed = True
                        break
                    destination = upstream if source is self.connection else self.connection
                    destination.sendall(chunk)
                if closed:
                    break
        finally:
            upstream.close()

    def log_message(self, _format, *_args):
        return


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_certificate(directory: Path) -> tuple[Path, Path]:
    key = directory / "origin.key"
    cert = directory / "origin.crt"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(cert), "-days", "1",
            "-subj", "/CN=localhost",
            "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return cert, key


def run(expected: str) -> dict:
    version = requests.__version__
    parts = tuple(int(part) for part in version.split(".")[:3])
    if expected == "leak" and not (parts < (2, 31, 0)):
        raise SystemExit(f"Expected vulnerable Requests <2.31.0, got {version}")
    if expected == "blocked" and not (parts >= (2, 31, 0)):
        raise SystemExit(f"Expected fixed Requests >=2.31.0, got {version}")

    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    with tempfile.TemporaryDirectory(prefix="lab07-loopback-") as temp:
        cert, key = make_certificate(Path(temp))
        observed: list[dict] = []
        origin = ThreadingHTTPServer(("127.0.0.1", 0), OriginHandler)
        origin.observed = observed
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certfile=str(cert), keyfile=str(key))
        origin.socket = context.wrap_socket(origin.socket, server_side=True)
        origin_thread = threading.Thread(target=origin.serve_forever, daemon=True)
        origin_thread.start()

        proxy = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackProxyHandler)
        proxy.origin_port = origin.server_port
        proxy.proxy_auth_headers = []
        proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()

        proxy_url = (
            f"http://{PROXY_USERNAME}:{PROXY_PASSWORD}@127.0.0.1:"
            f"{proxy.server_port}"
        )
        session = requests.Session()
        session.trust_env = False
        session.proxies = {"https": proxy_url}
        try:
            response = session.get(
                f"https://127.0.0.1:{origin.server_port}/start",
                verify=False,
                timeout=8,
                allow_redirects=True,
            )
            response.raise_for_status()
            if response.text != "LAB07_LOOPBACK_ORIGIN_OK":
                raise AssertionError("Unexpected local origin response")
            deadline = time.monotonic() + 2
            while not any(item["path"] == "/sink" for item in observed):
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
            sink = next(
                (item for item in observed if item["path"] == "/sink"),
                None,
            )
            if sink is None:
                raise AssertionError(f"Local HTTPS sink was not reached: {observed}")
            leaked = sink["proxy_authorization"] is not None
            expected_leak = expected == "leak"
            if leaked != expected_leak:
                raise AssertionError(
                    f"Requests {version}: expected origin leak={expected_leak}, "
                    f"observed leak={leaked}; sink={sink}; proxy_auth_seen="
                    f"{proxy.proxy_auth_headers}"
                )
            if not proxy.proxy_auth_headers or not all(
                value and value.startswith("Basic ") for value in proxy.proxy_auth_headers
            ):
                raise AssertionError("Proxy did not receive synthetic Basic proxy auth")
            return {
                "lab_id": "07",
                "verification": "loopback-network",
                "requests_version": version,
                "expected": expected,
                "proxy_received_synthetic_auth": True,
                "origin_received_proxy_authorization": leaked,
                "origin_sink_path": sink["path"],
                "external_network_used": False,
                "real_credentials_used": False,
                "result": "PASS",
            }
        finally:
            session.close()
            proxy.shutdown()
            origin.shutdown()
            proxy.server_close()
            origin.server_close()
            proxy_thread.join(timeout=1)
            origin_thread.join(timeout=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect", choices=("leak", "blocked"), required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.expect), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
