#!/usr/bin/env python3
"""Root-only, socket-activated read broker. No HTTP, mutation or arbitrary argv."""
import os
import pwd
import socket
import struct
import time

import config_manager as cm
import node_api_protocol as protocol
import watcher


def dispatch(command):
    if command == b"node":
        node, mode, eligible, membership = watcher.deployment()
        return {"ok": True, "read_only": True, "schema_version": 1,
                "node": node, "mode": mode, "membership": membership,
                "eligible_nodes": sorted(eligible) if eligible is not None else None,
                "observed_at": watcher.utcnow().isoformat(), "api_version": 1,
                "watcher_version": 1, "cli_version": None}
    if command in (b"base", b"extended"):
        return watcher.observe(connectivity=command == b"extended", vm_probe=False)
    return protocol.error("invalid-command")


def authorized(conn, uid):
    credentials = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                  struct.calcsize("3i"))
    _, peer_uid, _ = struct.unpack("3i", credentials)
    return peer_uid == uid


def read_command(conn):
    # Client must half-close after the exact token. Reject trailing or extra bytes.
    data = bytearray()
    deadline = time.monotonic() + 2
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        conn.settimeout(remaining)
        block = conn.recv(9 - len(data))
        if not block:
            break
        data.extend(block)
        if len(data) >= 9:
            return None
    command = bytes(data)
    return command if command in protocol.COMMANDS else None


def handle(conn, uid, observer=dispatch):
    try:
        if not authorized(conn, uid):
            return
        command = read_command(conn)
        if command is None:
            result = protocol.error("invalid-command")
        else:
            try:
                result = observer(command)
            except cm.ConfigError as exc:
                result = protocol.error("observation-timeout" if str(exc) == "inventory-timeout"
                                        else "observation-unavailable")
            except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
                result = protocol.error("observation-unavailable")
        try:
            payload = protocol.encode(result)
        except (ValueError, TypeError, OverflowError, RecursionError):
            payload = protocol.encode(protocol.error("response-unavailable"))
        conn.settimeout(5)
        conn.sendall(payload)
    except OSError:
        # Peer disconnected or local protocol timed out; no retry or mutation.
        return


def main():
    if os.geteuid() != 0:
        return 1
    uid = pwd.getpwnam("pveshare-api").pw_uid
    if uid == 0:
        return 1
    # systemd Accept=yes passes the connected full-duplex socket on stdin.
    with socket.socket(fileno=0) as conn:
        handle(conn, uid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
