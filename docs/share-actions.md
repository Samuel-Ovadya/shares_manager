# Explicit node-local share actions

> **Release status (2026-12-22):** This document describes an earlier design or implementation slice. For the current private HTTP architecture, automatic registration, standalone WebApp writes, deletion and experimental cluster boundaries, see [architecture](architecture.md) and the [deployment guide](../deploy/README.md). Historical TLS and standalone-only restrictions below are not the current WebApp deployment contract.

The standalone worker accepts two new operations, share-register and
share-mount. They are individual commands, not automatic reconciliation
actions. Each targets a single assigned global share ID on the local node.
Requests have the existing share revision/digest, expiry, and operation ID;
explicit enqueue approval uses the request digest. The queue holds no
credentials, shell commands, mount arguments or local file paths.

## Flow

1. Publish the global share definition and provision its host-local credential
   with credential_guard.py. For an existing legacy registration, adopt first.
2. Prepare an explicit registration request (only for a new registration).
3. Approve and enqueue; wait for the terminal result.
4. Prepare and approve an independent mount request. This is allowed for any
   assigned mount policy, including a share without guest attachments.
5. Read fresh watcher observations. Startup policy remains a separate
   preview/approval action.

Example from the installed worker directory, as root (use a disposable share
for first live validation):

    python3 -B operation_queue.py prepare-action share-register --share SHARE_ID
    python3 -B operation_queue.py prepare-action share-mount --share SHARE_ID

Each command prints a request and approval_digest. Save only the request
object to a private JSON file, review it, then:

    python3 -B operation_queue.py enqueue REQUEST.json --approve-digest DIGEST
    python3 -B operation_queue.py get OPERATION_ID

Prepare the mount request only after registration succeeds; do not enqueue
both blindly. Queue results distinguish:

| Operation | Outcome |
| --- | --- |
| register | share-registered, share-already-registered |
| mount | share-mounted, share-already-mounted |
| either | credential-not-provisioned, share-preconditions-failed |
| mount failure | access-denied, credential-missing, mount-failed |
| uncertain | share-outcome-uncertain, abandoned-claim |

The access-denied outcome is not proof of a wrong password; the future UI
offers a credential update or checking NAS permissions. The latest CLI
supports typed failures; an unrecognized CLI result is uncertain.

## Implementation boundaries

The executor holds the global configuration and registration locks; it
also holds the attachment lock for registration and pre/post observation.
The existing CLI acquires the attachment lock internally during a mount,
so it is released only for that invocation to avoid deadlock. Require
trusted CLI revision, complete warning-free local inventory, assigned
matching identity, and provisioned credential evidence for a new effect.
Existing verified mounts are no-ops even if credential readiness is
unknown; this is not an authentication test. Require a canonical private
root-controlled empty or absent target beneath /mnt/nas with existing
safe ancestors and no conflicting mount. Existing data is never deliberately
covered. These locks serialize cooperating management processes, not
arbitrary direct root changes or guest writes.

Registration writes only the legacy-compatible private configuration, the
standard systemd unit, and an empty mount directory if needed. The bound
credential file and manifest are untouched. The old presence-only
USERNAME field is set to provisioned; the actual credential file is
authoritative. Reload systemd only; never start/enable the unit. No
overwrite of pre-existing artifacts. A partial write or failed postcheck
is uncertain and requires operator review, not automatic rollback or
replay.

Mount calls the existing fixed single-share CLI command (no extra packages
installed by the worker; dependencies must already be present). It
requires a freshly verified matching mount after CLI success; typed
failure is persisted only when fresh observation confirms absence.
No remount, unmount, enable/disable, credential rewrite, or guest changes.
Timeout or interruption is uncertain, not automatically retried.

No cluster writes, WebUI transport, migration readiness or credential
authentication probes are added. The new action types are supported by
the existing worker service; install share_apply.py alongside the updated
operation_queue.py and queue_worker.py before restarting it. The preceding
credential_guard, watcher and CLI changes are prerequisites.

Validation: 16 targeted isolated tests for this feature, no full suite
rerun. Real systemd and SMB behavior require the future live PVE test.

## Explicit teardown

The standalone queue also accepts share-unmount and share-remove. Both
require fresh warning-free inventory, assigned identity, and the complete
global/registration/attachment lock set. Any managed attachment definition,
even detached, blocks these first conservative operations. A bounded scan
of local PVE guest configurations, storage configuration and directory
mappings also blocks detected direct target/ancestor references. This is
lexical evidence, not proof against arbitrary external aliases, manually
created bind mounts in other namespaces or concurrent uncoordinated changes.
Host mountinfo rejects nested mounts, stacked targets and shared mount
device IDs. Normal unmount is attempted once without force, lazy unmount,
process termination, guest changes or service policy changes. A verified
remaining mount yields unmount-failed. Unmount leaves systemd service
activity unchanged (an active oneshot may remain active); the watcher
reports actual mount state separately.

Removal requires an already-unmounted registration, inactive disabled
standard unit and verified bound local credential. It removes only the
exact local configuration, unit, credential and binding, reloads systemd,
and verifies absence. The directory, NAS files and global definition are
not removed. Interrupted teardown is uncertain, never auto-replayed.
An absent registration with remaining staged artifacts requires review.

The new share-dependency-not-cleared code is actionable in the UI; show
the operator that references must be reviewed before proceeding. Cluster
execution remains fail-closed.

Live validation: v2/live-share-actions.sh takes a pinned commit, verifies
downloaded module checksums, backs up previous code and requires an idle
standalone queue. It tests a disposable registered share, credential update
while mounted, mount/unmount, removal and exact production inventory/catalog
preservation. It stops on failure, preserves evidence, and intentionally
leaves the worker stopped if it was stopped for the test. No invalid password
is sent to the NAS. No automatic global definition deletion exists outside
the tightly scoped test cleanup. 12 new targeted isolated teardown tests passed;
live behavior remains to be validated.
