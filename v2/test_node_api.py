"""Isolated API, Unix protocol and actual mTLS handshake tests. No PVE operations."""
import asyncio
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import node_api
import node_api_broker as broker
import node_api_protocol as protocol
import config_manager as cm


def scope(path="/api/v1/status", query=b"", method="GET", headers=()):
    return {"type": "http", "path": path, "raw_path": path.encode(),
            "query_string": query, "method": method, "headers": headers}


def response(command):
    result = {"ok": True, "schema_version": 1, "read_only": True, "node": "node-a"}
    if command != b"node":
        result["probes"] = {"connectivity_requested": command == b"extended",
                            "vm_requested": False}
    return result


class API(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        async def request(command):
            self.calls.append(command)
            return response(command)
        self.api = node_api.NodeAPI("node-a", request)

    async def test_health_idle_no_probe(self):
        await asyncio.sleep(0.01)
        status, data = await self.api.route(scope("/api/v1/health"))
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(self.calls, [])

    async def test_routes(self):
        for path, query, command in (
            ("/api/v1/node", b"", b"node"), ("/api/v1/cluster", b"", b"node"),
            ("/api/v1/status", b"", b"base"),
            ("/api/v1/status", b"extended=true", b"extended"),
            ("/api/v1/status/extended", b"", b"extended"),
        ):
            self.assertEqual(await self.api.route(scope(path, query)), (200, response(command)))
        self.assertEqual(self.calls, [b"node", b"node", b"base", b"extended", b"extended"])

    async def test_no_mutation_or_vm_probe(self):
        for request, code in (
            (scope(method="POST"), 405), (scope("/api/v1/operations"), 404),
            (scope(query=b"probe_vms=true"), 400),
            (scope(query=b"extended=true&extended=true"), 400),
            (scope(headers=[(b"transfer-encoding", b"chunked")]), 400),
            (scope(headers=[(b"content-length", b"1")]), 400),
            ({**scope(), "raw_path": b"/api/v1/%73tatus"}, 400),
        ):
            self.assertEqual((await self.api.route(request))[0], code)
        self.assertEqual(self.calls, [])

    async def test_single_flight_no_queued_probes(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def request(command):
            started.set()
            await release.wait()
            return response(command)
        self.api.request = request
        task = asyncio.create_task(self.api.route(scope()))
        await started.wait()
        self.assertEqual((await self.api.route(scope()))[0], 429)
        self.assertEqual((await self.api.route(scope("/api/v1/health")))[0], 200)
        release.set()
        self.assertEqual((await task)[0], 200)
        self.assertEqual((await self.api.route(scope()))[0], 200)

    async def test_identity_and_probe_mismatch(self):
        async def request(command):
            return {**response(command), "node": "node-b"}
        self.api.request = request
        self.assertEqual((await self.api.route(scope()))[0], 503)
        async def wrong_probe(command):
            return response(b"extended")
        self.api.request = wrong_probe
        self.assertEqual((await self.api.route(scope()))[0], 503)

    async def test_timeout_and_error_sanitization(self):
        async def request(command):
            raise TimeoutError("secret")
        self.api.request = request
        self.assertEqual(await self.api.route(scope()), (504, protocol.error("observation-timeout")))
        async def fail(command):
            return protocol.error("private-detail")
        self.api.request = fail
        self.assertEqual(await self.api.route(scope()), (503, protocol.error("observation-unavailable")))

    async def test_invalid_schema_and_response_bound(self):
        async def request(command):
            return {**response(command), "schema_version": True}
        self.api.request = request
        self.assertEqual((await self.api.route(scope()))[0], 503)
        async def big(command):
            return {**response(command), "x": "x" * 1000}
        self.api.request = big
        with patch.object(protocol, "MAX_RESPONSE", 500):
            self.assertEqual((await self.api.route(scope()))[0], 503)

    async def test_unix_client_protocol(self):
        from unittest.mock import AsyncMock, Mock
        reader = Mock()
        reader.read = AsyncMock(side_effect=[protocol.encode(response(b"base")), b""])
        writer = Mock()
        writer.drain = AsyncMock()
        with patch.object(asyncio, "open_unix_connection", new=AsyncMock(return_value=(reader, writer))) as connect:
            self.assertEqual(await node_api.local_request(b"base", "/example.sock"), response(b"base"))
        connect.assert_awaited_once_with("/example.sock")
        writer.write.assert_called_once_with(b"base")
        writer.write_eof.assert_called_once()
        writer.close.assert_called_once()

    async def test_unix_client_timeout_and_bound(self):
        from unittest.mock import AsyncMock, Mock
        async def connect(path):
            await asyncio.sleep(10)
        with patch.object(asyncio, "open_unix_connection", new=connect):
            with self.assertRaises(TimeoutError):
                await node_api.local_request(b"base", "/example.sock", 0.01)
        reader = Mock()
        reader.read = AsyncMock(return_value=b"x" * 101)
        writer = Mock()
        writer.drain = AsyncMock()
        with patch.object(asyncio, "open_unix_connection", new=AsyncMock(return_value=(reader, writer))), \
                patch.object(protocol, "MAX_RESPONSE", 100):
            with self.assertRaises(ValueError):
                await node_api.local_request(b"base", "/example.sock")
        writer.close.assert_called_once()


class Broker(unittest.TestCase):
    def call(self, payload, uid=None, observer=response):
        a, b = socket.socketpair()
        with a, b:
            def serve():
                with b:
                    broker.handle(b, os.getuid() if uid is None else uid, observer)
            thread = threading.Thread(target=serve)
            thread.start()
            try:
                a.settimeout(3)
                a.sendall(payload)
                a.shutdown(socket.SHUT_WR)
                chunks = []
                while True:
                    block = a.recv(65536)
                    if not block:
                        break
                    chunks.append(block)
                return json.loads(b"".join(chunks)) if chunks else None
            except (ConnectionResetError, BrokenPipeError):
                return None
            finally:
                thread.join(4)
                self.assertFalse(thread.is_alive())

    def test_allowed_exact_commands(self):
        for command in protocol.COMMANDS:
            self.assertEqual(self.call(command), response(command))

    def test_invalid_or_trailing_command_never_invokes_observer(self):
        calls = []
        for payload in (b"mount", b"base\n", b"base extended", b"extendedX", b""):
            result = self.call(payload, observer=calls.append)
            if len(payload) >= 9:
                self.assertIn(result, (None, protocol.error("invalid-command")))
            else:
                self.assertEqual(result, protocol.error("invalid-command"))
        self.assertEqual(calls, [])

    def test_wrong_peer_is_denied(self):
        calls = []
        self.assertIsNone(self.call(b"base", uid=os.getuid()+1, observer=calls.append))
        self.assertEqual(calls, [])

    def test_dispatch_is_read_only_and_vm_off(self):
        with patch.object(broker.watcher, "observe", return_value={"data": 1}) as observe:
            self.assertEqual(broker.dispatch(b"base"), {"data": 1})
            observe.assert_called_once_with(connectivity=False, vm_probe=False)
        with patch.object(broker.watcher, "observe") as observe:
            broker.dispatch(b"extended")
            observe.assert_called_once_with(connectivity=True, vm_probe=False)
        with patch.object(broker.watcher, "deployment", return_value=("node-a", "standalone", {"node-a"}, None)), \
                patch.object(broker.watcher, "observe") as observe:
            self.assertEqual(broker.dispatch(b"node")["eligible_nodes"], ["node-a"])
            observe.assert_not_called()

    def test_broker_sanitizes_errors(self):
        def fail(command):
            raise cm.ConfigError("credential-private")
        self.assertEqual(self.call(b"base", observer=fail), protocol.error("observation-unavailable"))


@unittest.skipUnless(shutil.which("openssl") and os.geteuid() != 0, "requires openssl and non-root")
class TLS(unittest.TestCase):
    def test_actual_tls_authentication(self):
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            def openssl(*args):
                subprocess.run(["openssl", *args], cwd=d, check=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=15)
            for ca in ("server-ca", "backend-client-ca", "foreign-ca"):
                openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN="+ca, "-keyout", ca+".key", "-out", ca+".crt")
            for leaf, ca, usage, san in (
                ("node", "server-ca", "serverAuth", "IP:127.0.0.1"),
                ("backend", "backend-client-ca", "clientAuth", "DNS:backend"),
                ("foreign", "foreign-ca", "clientAuth", "DNS:foreign"),
            ):
                openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN="+leaf,
                        "-keyout", leaf+".key", "-out", leaf+".csr")
                (d/"ext").write_text("extendedKeyUsage="+usage+"\nsubjectAltName="+san+"\n")
                openssl("x509", "-req", "-in", leaf+".csr", "-CA", ca+".crt",
                        "-CAkey", ca+".key", "-CAcreateserial", "-days", "1",
                        "-extfile", "ext", "-out", leaf+".crt")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            proc = subprocess.Popen([sys.executable, str(Path(node_api.__file__).resolve()),
                "--bind", "127.0.0.1", "--node", "node-a", "--port", str(port),
                "--tls-dir", str(d)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            def fetch(client=None, path="/api/v1/health", ca="server-ca"):
                context = ssl.create_default_context(cafile=str(d/(ca+".crt")))
                if client:
                    context.load_cert_chain(str(d/(client+".crt")), str(d/(client+".key")))
                conn = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=2)
                try:
                    conn.request("GET", path)
                    resp = conn.getresponse()
                    return resp.status, json.loads(resp.read())
                finally:
                    conn.close()
            try:
                for _ in range(50):
                    if proc.poll() is not None:
                        self.fail("API exited before TLS test")
                    try:
                        status, data = fetch("backend")
                        break
                    except ConnectionRefusedError:
                        time.sleep(0.1)
                else:
                    self.fail("API did not start")
                self.assertEqual(status, 200)
                self.assertEqual(data["node"], "node-a")
                for client in (None, "foreign"):
                    with self.assertRaises((ssl.SSLError, ConnectionError, http.client.RemoteDisconnected)):
                        fetch(client)
                with self.assertRaises(ssl.SSLError):
                    fetch("backend", ca="foreign-ca")
            finally:
                proc.terminate()
                proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
