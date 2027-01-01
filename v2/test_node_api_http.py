import unittest
from node_api_http import PrivateHTTPAPI

class PrivateHTTPTest(unittest.IsolatedAsyncioTestCase):
    async def test_peer_and_forwarded_header(self):
        calls=[]
        async def request(token):
            calls.append(token)
            return {"ok":True,"schema_version":1,"read_only":True,"node":"node1",
                    "probes":{"connectivity_requested":False,"vm_requested":False}}
        api=PrivateHTTPAPI("node1","10.0.0.2",request)
        scope={"method":"GET","path":"/api/v1/status","headers":[(b"x-forwarded-for",b"10.0.0.2")]}
        self.assertEqual((await api.route({**scope,"client":("10.0.0.3",123)}))[0],403)
        self.assertEqual((await api.route(scope))[0],403)
        self.assertEqual(calls,[])
        self.assertEqual((await api.route({**scope,"client":("10.0.0.2",123),"method":"POST"}))[0],405)
        self.assertEqual(calls,[])
        self.assertEqual((await api.route({**scope,"client":("10.0.0.2",123)}))[0],200)
        self.assertEqual(calls,[b"base"])

    async def test_guest_reader_isolated_and_paired_only(self):
        import asyncio
        import hashlib
        import json
        token=b"a"*64
        started=asyncio.Event()
        release=asyncio.Event()
        async def guest(raw):
            started.set()
            await release.wait()
            return {"ok":True}
        async def write(raw):
            return {"ok":True}
        api=PrivateHTTPAPI("node1",write_request=write,guest_request=guest,token_hash=hashlib.sha256(token).digest())
        async def call(path,auth=True,scheme="https"):
            body=json.dumps({"command":"resolve-guest","node":"node1","vmid":"102"}).encode()
            scope={"type":"http","method":"POST","path":path,"scheme":scheme,
                "headers":[(b"content-type",b"application/json"),(b"content-length",str(len(body)).encode())]+
                ([(b"authorization",b"Bearer "+token)] if auth else [])}
            sent=[]
            async def receive():return {"type":"http.request","body":body}
            async def send(event):sent.append(event)
            await api(scope,receive,send)
            return sent[0]["status"]
        self.assertEqual(await call("/api/v1/guest-read",False),403)
        self.assertEqual(await call("/api/v1/guest-read",scheme="http"),403)
        first=asyncio.create_task(call("/api/v1/guest-read"))
        await started.wait()
        second=asyncio.create_task(call("/api/v1/guest-read"))
        await asyncio.sleep(0)
        self.assertEqual(await call("/api/v1/guest-read"),429)
        self.assertEqual(await call("/api/v1/write"),200)
        release.set()
        self.assertEqual(await first,200)
        self.assertEqual(await second,200)
