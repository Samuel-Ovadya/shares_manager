#!/usr/bin/env python3
"""Private HTTP mode for the existing read-only node API, with a fixed TCP peer."""
import argparse
import asyncio
import json
import ipaddress
import os
import node_api
import node_api_protocol as protocol


WRITE_SOCKET = "/run/pveshare-api/write.sock"
MAX_WRITE = 32768


async def local_write(raw):
    async def exchange():
        reader, writer = await asyncio.open_unix_connection(WRITE_SOCKET)
        try:
            writer.write(raw)
            await writer.drain()
            writer.write_eof()
            response = bytearray()
            while True:
                piece = await reader.read(65536)
                if not piece:
                    break
                response.extend(piece)
                if len(response) > protocol.MAX_RESPONSE:
                    raise ValueError("response-too-large")
            result = json.loads(response)
            if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                raise ValueError("invalid-response")
            return result
        finally:
            writer.close()
    return await asyncio.wait_for(exchange(), 85)


class PrivateHTTPAPI(node_api.NodeAPI):
    def __init__(self, node, client_ip, request=node_api.local_request, write_request=None):
        super().__init__(node, request)
        self.client_ip = ipaddress.IPv4Address(client_ip)
        self.write_request = write_request
        self.write_lock = asyncio.Lock()

    def allowed_peer(self, scope):
        peer = scope.get("client")
        try:
            permitted = peer is not None and ipaddress.IPv4Address(peer[0]) == self.client_ip
        except (ValueError, TypeError, IndexError):
            permitted = False
        return permitted

    async def route(self, scope):
        if not self.allowed_peer(scope):
            return 403, protocol.error("peer-not-allowed")
        return await super().route(scope)

    async def __call__(self, scope, receive, send):
        # Existing read API stays untouched; write route is disabled by default.
        if scope.get("type") != "http" or scope.get("path") != "/api/v1/write":
            return await super().__call__(scope, receive, send)
        def failure(code):
            return {"ok": False, "schema_version": 1, "error": code}
        if not self.allowed_peer(scope):
            status, result = 403, failure("peer-not-allowed")
        elif self.write_request is None:
            status, result = 404, failure("write-disabled")
        elif scope.get("method") != "POST":
            status, result = 405, failure("method-not-allowed")
        elif scope.get("query_string") or scope.get("raw_path", b"/api/v1/write") != b"/api/v1/write":
            status, result = 400, failure("invalid-path")
        elif self.write_lock.locked():
            status, result = 429, failure("write-busy")
        else:
            headers = scope.get("headers", ())
            types = [v for k, v in headers if k == b"content-type"]
            lengths = [v for k, v in headers if k == b"content-length"]
            if types != [b"application/json"] or any(k == b"transfer-encoding" for k, v in headers):
                status, result = 415, failure("json-required")
            elif len(lengths) != 1 or not lengths[0].isdigit() or len(lengths[0]) > 8 or not 0 < int(lengths[0]) <= MAX_WRITE:
                status, result = 413, failure("request-size-invalid")
            else:
                async with self.write_lock:
                    try:
                        raw = bytearray()
                        async with asyncio.timeout(5):
                            while True:
                                event = await receive()
                                if event["type"] != "http.request":
                                    raise ValueError("invalid-body")
                                raw.extend(event.get("body", b""))
                                if len(raw) > MAX_WRITE:
                                    raise ValueError("request-too-large")
                                if not event.get("more_body"):
                                    break
                        if len(raw) != int(lengths[0]):
                            raise ValueError("length-mismatch")
                        result = await self.write_request(bytes(raw))
                        status = 200 if result["ok"] is True else 409
                    except TimeoutError:
                        status, result = 504, failure("outcome-uncertain")
                    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
                        status, result = 503, failure("write-unavailable-or-uncertain")
        body = protocol.encode(result)
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json"), (b"cache-control", b"no-store"),
            (b"content-length", str(len(body)).encode()), (b"connection", b"close"),
        ]})
        await send({"type": "http.response.body", "body": body})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bind", required=True, type=ipaddress.IPv4Address)
    p.add_argument("--client-ip", required=True, type=ipaddress.IPv4Address)
    p.add_argument("--node", required=True)
    p.add_argument("--port", required=True, type=int)
    p.add_argument("--enable-writes", action="store_true", help="Enable separate opt-in local write broker")
    a = p.parse_args()
    if os.geteuid() == 0:
        p.error("network API must not run as root")
    if (any(x.is_unspecified or x.is_multicast or x.is_loopback or x.is_link_local
            or not x.is_private for x in (a.bind, a.client_ip))
            or a.bind == a.client_ip or not 1024 <= a.port <= 65535):
        p.error("distinct explicit private management and WebApp IPv4 addresses required")
    import uvicorn
    uvicorn.run(PrivateHTTPAPI(a.node, a.client_ip, write_request=local_write if a.enable_writes else None), host=str(a.bind), port=a.port,
                http="h11", ws="none", lifespan="off", interface="asgi3", loop="asyncio",
                proxy_headers=False, access_log=False, server_header=False, workers=1,
                limit_concurrency=16, backlog=16, timeout_keep_alive=2,
                timeout_graceful_shutdown=85, h11_max_incomplete_event_size=8192)


if __name__ == "__main__":
    main()
