"""Small fixed local protocol. No command strings, paths or user parameters."""
import json

SOCKET = "/run/pveshare-api/observer.sock"
COMMANDS = frozenset((b"node", b"base", b"extended"))
MAX_RESPONSE = 16 * 1024 * 1024
BROKER_TIMEOUT = 80


def encode(data):
    raw = json.dumps(data, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(raw) > MAX_RESPONSE:
        raise ValueError("response-too-large")
    return raw


def error(code):
    return {"ok": False, "schema_version": 1, "read_only": True, "error": code}
