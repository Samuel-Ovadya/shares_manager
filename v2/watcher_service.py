#!/usr/bin/env python3
"""Local, read-only periodic observer; no queue or reconciliation executor."""
import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import stat
import sys
import time

import config_manager as cm
import watcher

RUNTIME = Path("/run/pveshare-watcher")
SNAPSHOT = "status.json"
MAX_SNAPSHOT = 16 * 1024 * 1024
DEFAULT_BASE = 10
DEFAULT_EXTENDED = 30
INTERVAL_LIMIT = 3600


def iso(now):
    return now.isoformat()


def new_state(base_interval, extended_interval, probe_vms, now):
    return {"schema_version": 1, "read_only": True,
            "started_at": iso(now), "updated_at": iso(now),
            "intervals": {"base_seconds": base_interval, "extended_seconds": extended_interval},
            "extended_probes": {"connectivity": True, "vm": probe_vms},
            "base": {"last_attempt_at": None, "last_finished_at": None,
                     "last_error": None, "last_success": None},
            "extended": {"last_attempt_at": None, "last_finished_at": None,
                         "last_error": None, "last_success": None}}


def attempt(state, extended, observer=watcher.observe, clock=watcher.utcnow):
    """One observation at a time. Extended polls also provide base observations."""
    started = clock()
    names = ("base", "extended") if extended else ("base",)
    try:
        result = observer(extended, extended and state["extended_probes"]["vm"])
        cm.require(isinstance(result, dict) and result.get("ok") is True
                   and result.get("read_only") is True, "invalid-observation-result")
        # Snapshot data remains the exact validated observer result, not synthesized runtime.
        error = None
    except (cm.ConfigError, OSError, ValueError, OverflowError, RecursionError):
        result, error = None, "observation-unavailable"
    finished = clock()
    for name in names:
        stream = state[name]
        stream.update(last_attempt_at=iso(started), last_finished_at=iso(finished),
                      last_error=error)
        if result is not None:
            stream["last_success"] = result
    state["updated_at"] = iso(finished)
    return result is not None


def runtime_fd():
    fd = os.open(RUNTIME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    st = os.fstat(fd)
    if st.st_uid != 0 or st.st_mode & 0o077:
        os.close(fd)
        raise cm.ConfigError("unsafe-runtime-directory")
    return fd


def acquire_lock(dirfd):
    fd = os.open("observer.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                 0o600, dir_fd=dirfd)
    try:
        st = os.fstat(fd)
        cm.require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o077,
                   "unsafe-observer-lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


def atomic_publish(dirfd, state):
    raw = (json.dumps(state, separators=(",", ":")) + "\n").encode()
    cm.require(len(raw) <= MAX_SNAPSHOT, "snapshot-too-large")
    name = ".status-" + secrets.token_hex(16)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=dirfd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
        os.replace(name, SNAPSHOT, src_dir_fd=dirfd, dst_dir_fd=dirfd)
    finally:
        try:
            os.unlink(name, dir_fd=dirfd)
        except FileNotFoundError:
            pass


def read_snapshot(dirfd):
    fd = os.open(SNAPSHOT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dirfd)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        cm.require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o077,
                   "unsafe-snapshot")
        return cm.strict_json(stream.read(MAX_SNAPSHOT + 1), MAX_SNAPSHOT)


def stream_freshness(stream, interval, now):
    prior = stream["last_success"]
    if prior is None:
        return {"state": "unknown", "age_seconds": None}
    age = (now - watcher.timestamp(prior["observed_at"])).total_seconds()
    if age < -5:
        health = "clock-uncertain"
    elif age > interval * 3:
        health = "stale"
    elif stream["last_error"] is not None:
        health = "degraded"
    else:
        health = "fresh"
    return {"state": health, "age_seconds": round(max(age, 0), 3) if age >= -5 else None}


def status_view(state, now):
    """Calculate age when read, including when the daemon has stopped."""
    cm.require(isinstance(state, dict) and state.get("schema_version") == 1
               and state.get("read_only") is True, "invalid-snapshot")
    base = state["base"]["last_success"]
    extended = state["extended"]["last_success"]
    freshness = {name: stream_freshness(state[name], state["intervals"][name+"_seconds"], now)
                 for name in ("base", "extended")}
    compatible = bool(base and extended and base["node"] == extended["node"]
                      and base["mode"] == extended["mode"]
                      and base["catalog_fingerprint"] == extended["catalog_fingerprint"])
    return {**state, "read_at": iso(now), "freshness": freshness,
            "extended_catalog_matches_base": compatible,
            # Consumers still need per-resource identity/owner continuity. Never merge
            # extended data into a newer base observation or infer a repair permission.
            "extended_requires_resource_identity_check": True}


def run_loop(state, publish, poll=attempt, monotonic=time.monotonic, sleep=time.sleep,
             log=lambda message: print(message, file=sys.stderr, flush=True)):
    next_base = next_extended = monotonic()
    publish(state)  # Fresh startup is unknown until the first observation finishes.
    failures = 0
    while True:
        now = monotonic()
        if now < min(next_base, next_extended):
            sleep(min(next_base, next_extended) - now)
            continue
        extended = now >= next_extended
        ok = poll(state, extended)
        publish(state)
        finished = monotonic()
        if not ok:
            failures += 1
            if failures == 1 or failures % 10 == 0:
                log("pveshare-watcher: observation unavailable; retaining last success")
        else:
            if failures:
                log("pveshare-watcher: observation recovered")
            failures = 0
        # Fixed delay after completion, no pile-up or overlapping polls.
        # A failed probe backs off within the configured interval policy.
        delay = min(60, 2**min(failures, 6)) if failures else 0
        next_base = finished + max(state["intervals"]["base_seconds"], delay)
        if extended:
            next_extended = finished + max(state["intervals"]["extended_seconds"], delay)
        elif failures:
            next_extended = max(next_extended, finished + delay)


def interval(value):
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected integer seconds") from exc
    if not 1 <= result <= INTERVAL_LIMIT:
        raise argparse.ArgumentTypeError("interval must be between 1 and 3600 seconds")
    return result


def stop(_signal, _frame):
    # Raise through watcher's subprocess finally block for cleanup.
    raise SystemExit(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    runner = sub.add_parser("run")
    runner.add_argument("--base-interval", type=interval, default=DEFAULT_BASE)
    runner.add_argument("--extended-interval", type=interval, default=DEFAULT_EXTENDED)
    runner.add_argument("--probe-vms", action="store_true",
                        help="Opt in to all locally owned VM attachment probes")
    sub.add_parser("status", help="Read local snapshot with calculated freshness")
    args = parser.parse_args()
    dirfd = lock = None
    try:
        cm.require(os.geteuid() == 0, "observer-requires-root")
        dirfd = runtime_fd()
        if args.command == "status":
            print(json.dumps(status_view(read_snapshot(dirfd), watcher.utcnow()),
                             separators=(",", ":")))
            return 0
        cm.require(args.extended_interval >= args.base_interval, "invalid-interval-order")
        lock = acquire_lock(dirfd)
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        state = new_state(args.base_interval, args.extended_interval, args.probe_vms, watcher.utcnow())
        run_loop(state, lambda snapshot: atomic_publish(dirfd, snapshot))
        return 0
    except (cm.ConfigError, OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        if args.command == "status":
            print(json.dumps({"schema_version": 1, "read_only": True,
                              "error": "snapshot-unavailable"}))
        else:
            print("pveshare-watcher: service or snapshot unavailable", file=sys.stderr)
        return 1
    finally:
        if lock is not None:
            os.close(lock)
        if dirfd is not None:
            os.close(dirfd)


if __name__ == "__main__":
    sys.exit(main())
