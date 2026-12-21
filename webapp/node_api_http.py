#!/usr/bin/env python3
"""Private HTTP mode for the existing read-only node API, with a fixed TCP peer."""
import argparse
import ipaddress
import os
import node_api
import node_api_protocol as protocol


class PrivateHTTPAPI(node_api.NodeAPI):
    def __init__(self, node, client_ip, request=node_api.local_request):
        super().__init__(node, request)
        self.client_ip = ipaddress.IPv4Address(client_ip)

    async def route(self, scope):
        peer = scope.get("client")
        try:
            permitted = peer is not None and ipaddress.IPv4Address(peer[0]) == self.client_ip
        except (ValueError, TypeError, IndexError):
            permitted = False
        if not permitted:
            return 403, protocol.error("peer-not-allowed")
        return await super().route(scope)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bind", required=True, type=ipaddress.IPv4Address)
    p.add_argument("--client-ip", required=True, type=ipaddress.IPv4Address)
    p.add_argument("--node", required=True)
    p.add_argument("--port", required=True, type=int)
    a = p.parse_args()
    if os.geteuid() == 0:
        p.error("network API must not run as root")
    if (any(x.is_unspecified or x.is_multicast or x.is_loopback or x.is_link_local
            or not x.is_private for x in (a.bind, a.client_ip))
            or a.bind == a.client_ip or not 1024 <= a.port <= 65535):
        p.error("distinct explicit private management and WebApp IPv4 addresses required")
    import uvicorn
    uvicorn.run(PrivateHTTPAPI(a.node, a.client_ip), host=str(a.bind), port=a.port,
                http="h11", ws="none", lifespan="off", interface="asgi3", loop="asyncio",
                proxy_headers=False, access_log=False, server_header=False, workers=1,
                limit_concurrency=16, backlog=16, timeout_keep_alive=2,
                timeout_graceful_shutdown=85, h11_max_incomplete_event_size=8192)


if __name__ == "__main__":
    main()
