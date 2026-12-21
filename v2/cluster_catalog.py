"""Cluster catalog scope and locked publication primitive.

Not a production write entry point: a native pmxcfs distributed lock is required
around publish_locked, including catalog validation and read-back. No local
flock is promoted to a distributed lock.
"""
from dataclasses import dataclass
import config_manager as cm
import watcher


@dataclass(frozen=True)
class Scope:
    node: str
    mode: str
    members: frozenset


def scope(deployment=watcher.deployment):
    node, mode, eligible, membership = deployment()
    cm.require(cm.matches(cm.NODE, node), "unverified node")
    if mode == "standalone":
        cm.require(eligible == {node} and membership is None, "unverified standalone scope")
    else:
        cm.require(mode == "clustered" and isinstance(membership, dict) and
                   membership.get("quorate") is True and isinstance(membership.get("nodes"), dict)
                   and membership["nodes"].get(node) is True and
                   eligible == set(membership["nodes"]), "cluster quorum or membership unavailable")
    cm.require(isinstance(eligible, (set, frozenset)) and 1 <= len(eligible) <= 256 and
               all(cm.matches(cm.NODE, n) for n in eligible), "unverified eligible nodes")
    return Scope(node, mode, frozenset(eligible))


def publish_locked(directory, candidate, revision, expected, read_scope=scope):
    """Only invoke inside the local standalone OR native cluster catalog lock."""
    cm.require(isinstance(expected, Scope) and expected.mode in ("standalone", "clustered"),
               "invalid publication scope")

    def recheck():
        cm.require(read_scope() == expected, "deployment or membership changed; refusing publication")
        return expected.node

    recheck()
    return cm.publish_definition(directory, candidate, revision, expected.node, recheck,
                                 eligible_nodes=expected.members if expected.mode == "clustered" else None)
