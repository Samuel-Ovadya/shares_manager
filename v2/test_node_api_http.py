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
