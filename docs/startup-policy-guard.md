# Startup policy preflight (standalone)

`v2/startup_guard.py SHARE_ID` runs as root on the Proxmox host alongside
`watcher.py` and `config_manager.py`. No extra packages or daemon. It is a
read-only diagnostic, **not an executable plan or approval token**.

The preflight checks the standalone pmxcfs identity, assigned desired share
and revision, matching local registration and mounted filesystem, and a
stable pair of fresh watcher observations without VM probing. It accepts
only enabled/disabled persistent unit states and stable active/exited or
inactive/dead service states. It requires a root-owned, non-writable-by-others
regular generated unit with the exact expected bytes and trusted CLI path,
no aliases/overrides, and no pending daemon reload. It reports current and
desired startup settings, catalog fingerprint and unit SHA-256. Rejects
unrelated share findings, unknown evidence and changed observations. It
deliberately does not attempt repairs on absent mounts or validate
credential readiness, guest runtime, or migration readiness.

Example (on a host with the existing watcher installation):

    cd /opt/pveshare-watcher
    python3 -B startup_guard.py SHARE_ID | python3 -m json.tool

The existing queue remains preview-only. Future apply must bind explicit
operator approval to exact preconditions, recheck under cooperating locks,
and verify postconditions. Existing CLI add/share actions release the
registration lock before enable/disable; attachment startup can also
rewrite share units outside that lock. Before enabling mutations, close
those concurrency gaps without holding a lock across a systemd operation
that invokes a CLI command requiring the same lock. Root changes outside
the manager cannot be fully serialized; ambiguous outcomes must be reported,
not replayed. No automatic repair or changes to legacy enable/disable
semantics.
