#!/usr/bin/env python3
"""Read-only aggregation of trusted per-node watcher snapshots.

The CLI reads only the local snapshot; remote transport is deliberately separate.
"""
import argparse
import json
import os
import sys

import attachment_manager as am
import config_manager as cm
import watcher
import watcher_service as service


def need(condition, reason):
    cm.require(condition, reason)


def observations(result, node):
    """Return allowlisted actual CLI fields; no requested state or error text."""
    groups = {}
    for kind, validate in (("shares", watcher.public_share),
                           ("attachments", lambda row: watcher.public_attachment(row, node))):
        raw = result.get(kind)
        need(isinstance(raw, list) and len(raw) <= watcher.MAX_ROWS, "invalid-observations")
        seen = {}
        for row in raw:
            need(isinstance(row, dict) and "observed" in row, "invalid-observation-row")
            actual = row["observed"]
            # Share catalog may contain desired-only registrations.
            if kind == "shares" and actual is None:
                continue
            item = validate(actual)
            need(row.get("id") == item["id"] and item["id"] not in seen,
                 "invalid-observation-identity")
            seen[item["id"]] = item
        groups[kind] = list(seen.values())
    return groups


def node_status(node, online, snapshot, mode, membership, catalog, attachments, now, roster_verified):
    row = {"node": node, "member_online": online, "health": "missing",
           "age_seconds": None, "catalog_matches": None, "membership_matches": None,
           "current": False, "last_observation": None}
    if snapshot is None:
        return row
    try:
        need(isinstance(snapshot, dict) and type(snapshot.get("schema_version")) is int
             and snapshot["schema_version"] == 1 and snapshot.get("read_only") is True,
             "invalid-snapshot")
        interval = snapshot["intervals"]["base_seconds"]
        need(type(interval) is int and 1 <= interval <= service.INTERVAL_LIMIT, "invalid-interval")
        stream = snapshot["base"]
        result = stream["last_success"]
        if result is None:
            row["health"] = "unknown"
            return row
        need(isinstance(result, dict) and result.get("ok") is True
             and result.get("read_only") is True and type(result.get("schema_version")) is int
             and result["schema_version"] == 1 and result.get("node") == node,
             "invalid-node-observation")
        need(type(result.get("warning_count")) is int and result["warning_count"] >= 0
             and type(result.get("inventory_complete_for_absence")) is bool,
             "invalid-inventory-metadata")
        need(not (result["warning_count"] and result["inventory_complete_for_absence"]),
             "contradictory-inventory-metadata")
        evidence = observations(result, node)
        stamp = watcher.timestamp(result["observed_at"])
        fresh = service.stream_freshness(stream, interval, now)
        row["catalog_matches"] = (result["catalog_fingerprint"] == catalog
            and result.get("attachment_catalog", {}).get("fingerprint") == attachments)
        row["membership_matches"] = (result.get("mode") == mode
            and result.get("membership") == membership)
        row.update(health=fresh["state"], age_seconds=fresh["age_seconds"],
                   last_observation={"observed_at": stamp.isoformat(),
                     "warning_count": result["warning_count"],
                     "inventory_complete_for_absence": result["inventory_complete_for_absence"],
                     **evidence})
        row["current"] = bool(roster_verified and online is True and
                              fresh["state"] == "fresh" and row["catalog_matches"]
                              and row["membership_matches"])
        return row
    except (cm.ConfigError, OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return {"node": node, "member_online": online, "health": "invalid",
                "age_seconds": None, "catalog_matches": None, "membership_matches": None,
                "current": False, "last_observation": None}


def aggregate(deployment, catalog, attachments, snapshots, now):
    """Pure aggregation; snapshots must be bound to trusted node identities by caller."""
    node, mode, eligible, membership = deployment
    roster = membership["nodes"] if membership is not None else {
        node: True if mode == "standalone" else None}
    verified = eligible is not None
    need(not (set(snapshots) - set(roster)), "unexpected-snapshot-node")
    rows = [node_status(name, online, snapshots.get(name), mode, membership, catalog,
                        attachments, now, verified) for name, online in sorted(roster.items())]
    return {"ok": True, "schema_version": 1, "read_only": True,
            "mode": mode, "roster_verified": verified, "quorate": (
                membership["quorate"] if membership else None),
            "generated_at": now.isoformat(), "nodes": rows,
            "current_node_count": sum(row["current"] for row in rows),
            "expected_node_count": len(rows) if verified else None}


def catalog_identity():
    return (watcher.fingerprint(cm.list_definitions(cm.DEFAULT_DIRECTORY)),
            am.fingerprint(am.list_definitions()))


def collect(fresh=False):
    need(os.geteuid() == 0, "observer-requires-root")
    deployment = watcher.deployment()
    catalog, attachments = catalog_identity()
    snapshot = None
    if fresh:
        # No service restart or publication; one independent observation.
        state = service.new_state(service.DEFAULT_BASE, service.DEFAULT_EXTENDED,
                                  False, watcher.utcnow())
        service.attempt(state, False)
        snapshot = state
    else:
        fd = None
        try:
            fd = service.runtime_fd()
            snapshot = service.read_snapshot(fd)
        except FileNotFoundError:
            pass
        except (OSError, cm.ConfigError, ValueError, OverflowError, RecursionError):
            snapshot = {}  # Present but unsafe, malformed or unreadable is not missing.
        finally:
            if fd is not None:
                os.close(fd)
    need(deployment == watcher.deployment() and (catalog, attachments) == catalog_identity(),
         "context-changed-during-aggregation")
    return aggregate(deployment, catalog, attachments, {deployment[0]: snapshot}, watcher.utcnow())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fresh", action="store_true",
                        help="Take one fresh local CLI observation instead of reading the local daemon snapshot")
    args = parser.parse_args()
    try:
        print(json.dumps(collect(args.fresh), separators=(",", ":")))
        return 0
    except (cm.ConfigError, OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print(json.dumps({"ok": False, "schema_version": 1, "read_only": True,
                          "error": "aggregation-unavailable"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
