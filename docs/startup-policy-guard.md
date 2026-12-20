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

The startup-only queue apply now binds explicit root operator approval to
this exact preflight, rechecks under cooperating locks, and verifies
postconditions. See reconcile-executor.md for the implemented contract. The service-policy lock update keeps the CLI registration lock through
share enable/disable, attachment startup/disable/removal, and legacy
attachment migration. Shared lock order is registration then attachments;
the latter is never held while waiting for systemd start/stop callbacks,
which need only the attachments lock. The startup-only executor
holds global-config, registration and attachments locks in that order
during preflight, policy-only enable/disable (never start/stop), and
postflight; no competing operation may acquire these in reverse order.
This update addresses cooperating service-policy writers, not every
legacy mount/remove or attachment lifecycle race. Actual systemd callback
behavior and deployment on all nodes still require validation. Root changes outside
the manager cannot be fully serialized; ambiguous outcomes must be reported,
not replayed. No automatic repair or changes to legacy enable/disable
semantics.
