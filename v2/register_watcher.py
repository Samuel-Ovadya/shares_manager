#!/usr/bin/env python3
"""Optional node installer enrollment step; no recurring observer or mutation."""
import argparse
import http.client
import ipaddress
import json
import sys
from urllib.parse import urlsplit

import config_manager as cm
import watcher

MAX_RESPONSE = 4096
PRIVATE = tuple(ipaddress.IPv4Network(n) for n in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def private_ipv4(value):
    try:
        address = ipaddress.IPv4Address(value)
    except (ValueError, TypeError) as exc:
        raise cm.ConfigError("private IPv4 required") from exc
    cm.require(any(address in network for network in PRIVATE), "private IPv4 required")
    return str(address)


def destination(url):
    try:
        parsed = urlsplit(url)
        cm.require(parsed.scheme == "http" and parsed.hostname and
                   not parsed.username and not parsed.password and
                   parsed.path in ("", "/") and not parsed.query and not parsed.fragment,
                   "use the direct private HTTP WebApp origin")
        host = private_ipv4(parsed.hostname)
        port = parsed.port if parsed.port is not None else 80
        cm.require(1 <= port <= 65535, "invalid WebApp port")
        return host, port
    except (ValueError, TypeError) as exc:
        raise cm.ConfigError("invalid WebApp origin") from exc


def register(url, source, node, connection=http.client.HTTPConnection):
    host, port = destination(url)
    source = private_ipv4(source)
    cm.require(source != host and cm.matches(cm.NODE, node), "invalid source or node")
    payload = json.dumps({"schema_version": 1, "node": node}).encode()
    conn = connection(host, port, timeout=8, source_address=(source, 0))
    try:
        conn.request("POST", "/api/v1/nodes/register", body=payload,
                     headers={"Content-Type": "application/json", "Connection": "close"})
        response = conn.getresponse()
        cm.require(response.status == 200, "WebApp enrollment rejected; inspect configuration")
        data = cm.strict_json(response.read(MAX_RESPONSE + 1), MAX_RESPONSE)
        cm.require(isinstance(data, dict) and data.get("ok") is True and
                   data.get("node") == node and data.get("registered") is True and
                   type(data.get("changed")) is bool, "invalid registration response")
        return data
    except (OSError, http.client.HTTPException) as exc:
        raise cm.ConfigError("enrollment unavailable; retry the same command after inspection") from exc
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--webapp-url", required=True)
    parser.add_argument("--node-api-ip", required=True, help="same management IPv4 as API bind")
    args = parser.parse_args()
    try:
        node, mode, _, _ = watcher.deployment()
        cm.require(mode in ("standalone", "clustered"), "unverified deployment")
        print(json.dumps(register(args.webapp_url, args.node_api_ip, node)))
        return 0
    except (cm.ConfigError, OSError, ValueError):
        print("Watcher enrollment failed; local services unchanged. Check direct URL, API and firewall.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
