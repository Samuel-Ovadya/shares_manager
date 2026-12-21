import json
import unittest
from node_api_http import PrivateHTTPAPI

class GateTest(unittest.IsolatedAsyncioTestCase):
    async def test_opt_in_and_scope(self):
        calls=[]
        async def write(raw):
            calls.append(json.loads(raw))
            return {"ok":True}
        raw=b'{"command":"catalog"}'
        async def call(api,patch=None,body=raw):
            scope={"type":"http","method":"POST","path":"/api/v1/write","client":("10.0.0.2",123),
                   "headers":[(b"content-type",b"application/json"),(b"content-length",str(len(body)).encode())]}
            scope.update(patch or {})
            sent=[]
            async def receive():return {"type":"http.request","body":body}
            async def send(item):sent.append(item)
            await api(scope,receive,send)
            return sent[0]["status"]
        disabled=PrivateHTTPAPI("node1","10.0.0.2")
        active=PrivateHTTPAPI("node1","10.0.0.2",write_request=write)
        self.assertEqual(await call(disabled),404)
        self.assertEqual(await call(active,{"client":("10.0.0.3",123)}),403)
        self.assertEqual(await call(active,{"method":"GET"}),405)
        self.assertEqual(await call(active,{"query_string":b"x=1"}),400)
        self.assertEqual(await call(active,{"headers":[]}),415)
        self.assertEqual(await call(active,body=b"x"*32769),413)
        self.assertEqual(calls,[])
        self.assertEqual(await call(active),200)
        self.assertEqual(calls,[{"command":"catalog"}])
