#!/usr/bin/env python3
"""Explicit legacy private HTTP or paired HTTPS for the node read/write API."""
import argparse
import asyncio
import json
import ipaddress
import hashlib
import hmac
import os
import re
import ssl
import stat
import node_api
import node_api_protocol as protocol


WRITE_SOCKET = "/run/pveshare-api/write.sock"
GUEST_SOCKET = "/run/pveshare-api/guest-reader.sock"
MAX_WRITE = 32768
MAX_GUEST_READ = 512
TOKEN = re.compile(rb"[0-9a-f]{64}")


def load_token_hash(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        raw = f.read(66)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid not in (0, os.geteuid())
                or st.st_mode & 0o037 or st.st_nlink != 1
                or not re.fullmatch(rb"[0-9a-f]{64}\n?", raw)):
            raise ValueError("invalid-node-credential")
        return bytes.fromhex(raw.strip().decode("ascii"))


async def local_write(raw, path=WRITE_SOCKET, timeout=85):
    async def exchange():
        reader, writer = await asyncio.open_unix_connection(path)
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
    return await asyncio.wait_for(exchange(), timeout)


async def local_guest_read(raw):
    return await local_write(raw, GUEST_SOCKET, 13)


class PrivateHTTPAPI(node_api.NodeAPI):
    def __init__(self, node, client_ip=None, request=node_api.local_request, write_request=None, *, token_hash=None, guest_request=None):
        super().__init__(node, request)
        if (client_ip is None) == (token_hash is None):
            raise ValueError("exactly-one-node-auth-mode-required")
        if token_hash is not None and (not isinstance(token_hash, bytes) or len(token_hash) != 32):
            raise ValueError("invalid-node-credential")
        self.client_ip = ipaddress.IPv4Address(client_ip) if client_ip is not None else None
        self.token_hash = token_hash
        self.write_request = write_request
        self.write_lock = asyncio.Lock()
        self.guest_request = guest_request
        self.guest_active = 0

    def allowed_peer(self, scope):
        if self.token_hash is not None:
            headers = [v for k, v in scope.get("headers", ()) if k == b"authorization"]
            return (scope.get("scheme") == "https" and len(headers) == 1
                    and headers[0].startswith(b"Bearer ") and TOKEN.fullmatch(headers[0][7:]) is not None
                    and hmac.compare_digest(hashlib.sha256(headers[0][7:]).digest(), self.token_hash))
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
        if scope.get("type") != "http" or scope.get("path") not in ("/api/v1/write", "/api/v1/guest-read"):
            return await super().__call__(scope, receive, send)
        guest = scope["path"] == "/api/v1/guest-read"
        request = self.guest_request if guest else self.write_request
        limit = MAX_GUEST_READ if guest else MAX_WRITE
        def failure(code):
            return {"ok": False, "schema_version": 1, "error": code}
        if not self.allowed_peer(scope):
            status, result = 403, failure("peer-not-allowed")
        elif request is None or (guest and self.token_hash is None):
            status, result = 404, failure("guest-read-disabled" if guest else "write-disabled")
        elif scope.get("method") != "POST":
            status, result = 405, failure("method-not-allowed")
        elif scope.get("query_string") or scope.get("raw_path", scope["path"].encode()) != scope["path"].encode():
            status, result = 400, failure("invalid-path")
        elif (guest and self.guest_active >= 2) or (not guest and self.write_lock.locked()):
            status, result = 429, failure("guest-reader-busy" if guest else "write-busy")
        else:
            headers = scope.get("headers", ())
            types = [v for k, v in headers if k == b"content-type"]
            lengths = [v for k, v in headers if k == b"content-length"]
            if types != [b"application/json"] or any(k == b"transfer-encoding" for k, v in headers):
                status, result = 415, failure("json-required")
            elif len(lengths) != 1 or not lengths[0].isdigit() or len(lengths[0]) > 8 or not 0 < int(lengths[0]) <= limit:
                status, result = 413, failure("request-size-invalid")
            else:
                if guest:
                    self.guest_active += 1
                else:
                    await self.write_lock.acquire()
                try:
                    try:
                        raw = bytearray()
                        async with asyncio.timeout(2 if guest else 5):
                            while True:
                                event = await receive()
                                if event["type"] != "http.request":
                                    raise ValueError("invalid-body")
                                raw.extend(event.get("body", b""))
                                if len(raw) > limit:
                                    raise ValueError("request-too-large")
                                if not event.get("more_body"):
                                    break
                        if len(raw) != int(lengths[0]):
                            raise ValueError("length-mismatch")
                        result = await request(bytes(raw))
                        status = 200 if result["ok"] is True else (503 if guest else 409)
                    except TimeoutError:
                        status, result = 504, failure("guest-read-timeout" if guest else "outcome-uncertain")
                    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
                        status, result = 503, failure("guest-read-unavailable" if guest else "write-unavailable-or-uncertain")
                finally:
                    if guest:
                        self.guest_active -= 1
                    else:
                        self.write_lock.release()
        body = protocol.encode(result)
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json"), (b"cache-control", b"no-store"),
            (b"content-length", str(len(body)).encode()), (b"connection", b"close"),
        ]})
        await send({"type": "http.response.body", "body": body})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bind", required=True, type=ipaddress.IPv4Address)
    auth = p.add_mutually_exclusive_group(required=True)
    auth.add_argument("--client-ip", type=ipaddress.IPv4Address)
    auth.add_argument("--identity-dir", help="Explicit paired HTTPS identity directory")
    p.add_argument("--node", required=True)
    p.add_argument("--port", required=True, type=int)
    p.add_argument("--enable-writes", action="store_true", help="Enable separate opt-in local write broker")
    a = p.parse_args()
    if os.geteuid() == 0:
        p.error("network API must not run as root")
    addresses = (a.bind,) if a.client_ip is None else (a.bind, a.client_ip)
    if (any(x.is_unspecified or x.is_multicast or x.is_loopback or x.is_link_local
            or not x.is_private for x in addresses)
            or a.bind == a.client_ip or not 1024 <= a.port <= 65535):
        p.error("distinct explicit private management and WebApp IPv4 addresses required")
    tls = {}
    token_hash = None
    if a.identity_dir:
        token_hash = load_token_hash(os.path.join(a.identity_dir, "token.sha256"))
        tls = {"ssl_certfile": os.path.join(a.identity_dir, "node.crt"),
               "ssl_keyfile": os.path.join(a.identity_dir, "node.key"),
               "ssl_version": ssl.PROTOCOL_TLS_SERVER}
    import uvicorn
    uvicorn.run(PrivateHTTPAPI(a.node, a.client_ip, write_request=local_write if a.enable_writes else None, token_hash=token_hash, guest_request=local_guest_read if token_hash is not None and a.enable_writes else None), host=str(a.bind), port=a.port, **tls,
                http="h11", ws="none", lifespan="off", interface="asgi3", loop="asyncio",
                proxy_headers=False, access_log=False, server_header=False, workers=1,
                limit_concurrency=16, backlog=16, timeout_keep_alive=2,
                timeout_graceful_shutdown=85, h11_max_incomplete_event_size=8192)


if __name__ == "__main__":
    main()
