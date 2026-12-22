# Global desired attachments — first slice

> **Release status (2026-12-22):** This document describes an earlier design or implementation slice. For the current private HTTP architecture, automatic registration, standalone WebApp writes, deletion and experimental cluster boundaries, see [architecture](architecture.md) and the [deployment guide](../deploy/README.md). Historical TLS and standalone-only restrictions below are not the current WebApp deployment contract.

The existing pmxcfs `/etc/pve/share-manager/attachments/<id>.conf` records
remain the CLI's execution records: they contain identity plus mutable
slot, mapping and attachment bookkeeping. Do not rewrite or migrate them
automatically. The new catalog is separate:

    /etc/pve/share-manager/attachment-definitions/<id>.json

Example:

    {
      "schema_version": 1,
      "revision": 1,
      "id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "share_id": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      "type": "vm",
      "vmid": "102",
      "subdir": "",
      "guest_path": "/mnt/work",
      "desired_attached": true,
      "startup_enabled": false
    }

For LXC, guest_path is required and absolute; for VM it may be empty and
does not imply a guest mount has been created. Subdir is canonical and
relative, or empty for share root. VMID is a canonical decimal string.
A definition can represent registration only (both policy booleans false).
Startup enabled requires desired attached; immediate runtime detach and
startup policy are distinct actions. Identity cannot be changed by
revision update. Conflicting guest paths (including nesting) or repeated
share/subdirectory for the same guest are rejected. This is deliberately
conservative.

There is no owner_node, slot, mapping, credentials, local host path, or
observed runtime state inside the desired definition. The owner is derived
from the live Proxmox guest roster, with guest type validation. The
watcher checks roster and attachment catalog stability across its existing
CLI poll. An owner change during observation invalidates the snapshot.

## Selected share distribution and migration

An attachment whose desired_attached is true requires its referenced share
on the current guest owner. This dependency follows the VMID rather than
the node that created the attachment. If the owner is not selected for
the share, report required-share-not-assigned. Do not silently edit share
assignments or provision credentials. In cluster mode the eligible node
roster is not yet validated, so readiness remains unknown; all mutations
are still standalone-only. An owner-dependent startup unit and destination
mount/mapping readiness must be addressed before migration is supported.
No migration is currently claimed safe.

The watcher adds a separate attachment_catalog object with its own
fingerprint, desired definitions, owner node, required share node,
assignment evidence, legacy registration evidence and findings. The
existing attachments array remains actual CLI observations and the
share catalog fingerprint is unchanged. The new registration state
not-observed is not proof that a guest mapping is absent. Existing
reconcile-preview only plans existing share and legacy attachment
observations; desired-attachment reconciliation will be added with the
attachment queue operations.

## Commands

Run with the installed Python modules as root:

    python3 -B attachment_manager.py list
    python3 -B attachment_manager.py preview-import
    python3 -B attachment_manager.py validate ATTACHMENT.json
    python3 -B attachment_manager.py apply ATTACHMENT.json --expected-revision 0

Preview imports only local, recognizable legacy attachments with known
configuration and startup state; runtime inside a VM need not be known.
VM directory mapping must match for attached VMs. Unknown or conflicting
records are reported as skipped. Preview does not publish any records.
Publication is an explicit local root operation with revision CAS,
existing share reference, current guest ownership and identity checks,
and shared global/registration/attachment locks. It never modifies guest
config, mount, unit or credentials. A new desired record with no legacy
registration is allowed; this is not an attach action.

Share teardown now conservatively blocks references from desired definitions
as well as existing legacy execution records. The standalone queue now exposes explicit register, attach, detach and
remove actions. Each request binds both share and attachment revisions and
digests, and requires explicit approval. For example:

    python3 -B operation_queue.py prepare-attachment-action attachment-register --attachment ATTACHMENT_ID

Enqueue the request with its approval digest using the existing queue protocol.
Device changes require stopped local guests; the desired record must already
request the operation. Attach requires a matching host mount. Detach and remove
require startup disabled, and remove requires verified absence of device,
mapping and unit. Remove deletes only the detached legacy and desired records.
The worker never initiates a guest start/stop, share mount or guest mount.

Cluster/migration coordination is not implemented in this increment. Direct external Proxmox operations are not
serialized by manager locks; avoid concurrent guest starts or administration.
The optional CT live test requires an existing disposable stopped CT. A
disposable VM is created without a disk, so this validates device/configuration
lifecycle, not guest runtime mounts. The existing mounted share is never
unmounted. Run the pinned `v2/live-attachment-actions.sh` as root after reviewing
the script; failure retains evidence and stops queue processing.

Targeted validation: 13 new executor/queue tests and five CLI checks for
stopped-CT observations and guarded attach/detach. No prior unrelated suite
was repeated.

Validation: 13 targeted isolated tests, including owner movement, stale
owner observation, desired-only teardown protection, schema, CAS, and
legacy import. No full regression suite or live PVE mutation tested.

## Attachment startup policy (standalone)

After registering and attaching the persistent Proxmox device, publish a
new revision with `desired_attached=true` and `startup_enabled=true`.
Prepare and approve the queue action:

    python3 -B operation_queue.py prepare-attachment-action attachment-enable-startup --attachment ATTACHMENT_ID

To disable, publish a new revision with `startup_enabled=false` (keep
`desired_attached=true`), then prepare/approve `attachment-disable-startup`.
Both actions are idempotent and preserve the attached device and mount.
The approval binds both share and attachment revisions. The worker holds
the global, registration and attachment locks across inspection and change.
It never uses systemctl --now, start, stop or the legacy enable/disable
attachment CLI commands. Disable deletes only the exact recognized inactive
unit; foreign, legacy, active or overridden units are blocked for review.

The new `share-attachment@ID.service` is an inactive-after-success oneshot.
Its boot execution checks the current desired policy, guest owner, persistent
device/mapping and actual host mount. It never attaches, detaches, mounts
inside a guest or repairs drift. The unit requires the existing share service
and orders itself before pve-guests.service; no ExecStop is defined. An
on-demand share can be pulled into boot by an explicitly enabled attachment
startup dependency; manual share policy cannot be used to enable this unit.
Always shares already enabled at boot can use an existing private imported
credential with unverified provisioning metadata; new on-demand dependencies
require provisioned metadata. Neither is proof of NAS authentication.

This ordering is not an enforcement hook for individual guest start, HA or
migration, and a failed verifier does not globally prevent guest autostart.
Disabling this attachment unit does not remove the persistent PVE device;
the configured device can still be presented when a guest starts. To remove
that device, explicitly detach. Before changing a share to manual or changing
its assignment, disable and reconcile affected attachment startup units;
a still-enabled dependency can otherwise pull in the share service at boot.
Legacy attachment startup units are not automatically converted.

Live test: `v2/live-attachment-startup.sh` verifies the prior module baseline
and upgrades only the changed files. It creates one empty VM, attaches it for
test setup, exercises enable, idempotency, the systemd verifier, disable and
idempotency, then cleans up. It checks that the VM remains stopped, its
configuration is unchanged during policy changes, and the original mount ID
and share service activation timestamp are preserved. It does not reboot
the node or start a VM, and does not exercise the old lifecycle twice.
