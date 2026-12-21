#!/usr/bin/env python3
"""Unprivileged ASGI read-only API. TLS is terminated by Uvicorn, not the broker."""
import argparse
import asyncio
import ipaddress
import json
import os
import re
import ssl

import node_api_protocol as protocol

NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
TLS_DIR = "/etc/pveshare-api/tls"


async def local_request(command, path=protocol.SOCKET, timeout=protocol.BROKER_TIMEOUT):
    async def exchange():
        reader, writer = await asyncio.open_unix_connection(path)
        try:
            writer.write(command)
            await writer.drain()
            writer.write_eof()
            raw = bytearray()
            while True:
                block = await reader.read(65536)
                if not block:
                    break
                raw.extend(block)
                if len(raw) > protocol.MAX_RESPONSE:
                    raise ValueError("response-too-large")
            return json.loads(raw)
        finally:
            writer.close()
    return await asyncio.wait_for(exchange(), timeout)


class NodeAPI:
    def __init__(self, node, request=local_request):
        if not NODE.fullmatch(node):
            raise ValueError("invalid-node")
        self.node = node
        self.request = request
        self.lock = asyncio.Lock()

    async def route(self, scope):
        if scope.get("method") != "GET":
            return 405, protocol.error("method-not-allowed")
        path = scope.get("path")
        raw_path = scope.get("raw_path")
        if raw_path is not None and raw_path != path.encode("utf-8"):
            return 400, protocol.error("invalid-path")
        query = scope.get("query_string", b"")
        # This API intentionally accepts no request bodies or transfer encoding.
        headers = scope.get("headers", ())
        if any(k == b"transfer-encoding" or (k == b"content-length" and v != b"0")
               for k, v in headers):
            return 400, protocol.error("request-body-not-allowed")
        if path == "/api/v1/health" and not query:
            return 200, {"ok": True, "schema_version": 1, "read_only": True,
                         "api_version": 1, "node": self.node}
        if path in ("/api/v1/node", "/api/v1/cluster") and not query:
            command = b"node"
        elif path == "/api/v1/status" and query in (b"", b"extended=true"):
            command = b"extended" if query else b"base"
        elif path == "/api/v1/status/extended" and not query:
            command = b"extended"
        elif path in ("/api/v1/health", "/api/v1/node", "/api/v1/cluster",
                      "/api/v1/status", "/api/v1/status/extended"):
            return 400, protocol.error("invalid-query")
        else:
            return 404, protocol.error("not-found")
        # One in-progress broker request, no queued probes and no cached success.
        if self.lock.locked():
            return 429, protocol.error("observer-busy")
        async with self.lock:
            try:
                result = await self.request(command)
                if not isinstance(result, dict) or type(result.get("schema_version")) is not int \
                        or result["schema_version"] != 1 or result.get("read_only") is not True:
                    raise ValueError("invalid-response")
                if result.get("ok") is not True:
                    status = 504 if result.get("error") == "observation-timeout" else 503
                    return status, protocol.error("observation-timeout" if status == 504
                                                  else "observation-unavailable")
                if result.get("node") != self.node:
                    raise ValueError("node-identity-mismatch")
                if command != b"node" and result.get("probes") != {
                    "connectivity_requested": command == b"extended", "vm_requested": False
                }:
                    raise ValueError("invalid-probe-response")
                # Validate size before responding even with alternate request functions.
                protocol.encode(result)
                return 200, result
            except TimeoutError:
                return 504, protocol.error("observation-timeout")
            except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
                return 503, protocol.error("observation-unavailable")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return
        status, result = await self.route(scope)
        body = protocol.encode(result)
        headers = [(b"content-type", b"application/json"), (b"cache-control", b"no-store"),
                   (b"content-length", str(len(body)).encode()), (b"connection", b"close"),
                   (b"x-content-type-options", b"nosniff")]
        if status == 405:
            headers.append((b"allow", b"GET"))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", required=True, type=ipaddress.ip_address)
    parser.add_argument("--node", required=True)
    parser.add_argument("--port", type=int, default=9443)
    parser.add_argument("--tls-dir", default=TLS_DIR)
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("network API must not run as root")
    if args.bind.is_unspecified or args.bind.is_multicast or not 1024 <= args.port <= 65535:
        parser.error("explicit non-wildcard management IP and unprivileged port required")
    # Use distro-maintained Uvicorn + h11; no custom HTTP parser or TLS crypto.
    import uvicorn
    uvicorn.run(NodeAPI(args.node), host=str(args.bind), port=args.port,
                ssl_keyfile=os.path.join(args.tls_dir, "node.key"),
                ssl_certfile=os.path.join(args.tls_dir, "node.crt"),
                ssl_ca_certs=os.path.join(args.tls_dir, "backend-client-ca.crt"),
                ssl_cert_reqs=ssl.CERT_REQUIRED, ssl_version=ssl.PROTOCOL_TLS_SERVER,
                http="h11", ws="none", lifespan="off", interface="asgi3", loop="asyncio",
                proxy_headers=False, access_log=False, server_header=False, workers=1,
                limit_concurrency=16, backlog=16, timeout_keep_alive=2,
                timeout_graceful_shutdown=85, h11_max_incomplete_event_size=8192)


if __name__ == "__main__":
    main()
