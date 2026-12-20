# Explicit node-local share actions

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
