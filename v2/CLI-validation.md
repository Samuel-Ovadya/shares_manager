# Shares Manager CLI validation

## Run regression tests

From the repository root:

```bash
bash -n v2/pve_share_manager.sh
python3 v2/test_cli.py v2/pve_share_manager.sh
```

Run tests as a regular user on Linux using Bash and Python 3.9 or newer. The harness replaces command boundaries and paths in a temporary copy. It uses no cluster credentials. The 60 checks include the original audit scenarios with a revised guest mock that applies writes, and a concurrency barrier before the registration lock. Bash syntax was checked separately.

## Read-only pilot on a disposable node

Inspect the script before running privileged commands. Back up share definitions, credentials, attachment records and related units privately before any write. Do not run two versions concurrently.

```bash
sudo bash v2/pve_share_manager.sh list --json
sudo bash v2/pve_share_manager.sh attachments --json
sudo bash v2/pve_share_manager.sh status --json
sudo bash v2/pve_share_manager.sh status --json --probe-vms --check-connectivity
```

The final command opts into executing /bin/cat /proc/self/mountinfo through the guest agent on configured Linux VMs, even if no guest path was registered. Exact VirtIO-FS tags identify observed mounts; the registered path is not modified. LXC inspection uses pct exec. Check the errors array even when ok is true. The top-level flag reports command completion. A failed probe can leave individual fields unknown. Direct current local guest configuration and directory mapping reads are preferred, with CLI/API fallbacks. Directory mappings and per-VM probes are cached only within an invocation. The inventory is local to the node and is collected over time. It does not resolve the cluster owner.

- Check mount_state for matching, absent, conflict or unknown. service_enabled and service_active describe different facts. The latter contains the systemd state string or null.
- configured describes the guest device or bind configuration. attached additionally checks the VM mapping. runtime is the independent in-guest observation. recorded_attached is historical. Never infer runtime from those other fields. observed_guest_paths is null if not inspected, [] if no matching mount was observed, or a list of discovered paths; a registered path still controls runtime matching when present. A missing host systemd unit reports not-found instead of an unavailable probe.
- Disable a service and manually unmount inside a test guest. Repeat status and verify the changed fields. Check mismatched slots, guest shutdown, stale mappings, systemd failures, boot and migration before enabling automated writes.
- The script keeps combined startup and runtime actions for compatibility. Read-only inventory never reconciles drift.

## Compatibility and limits

Records are parsed as data. Review errors for unsupported legacy quoting, unknown fields, control characters or noncanonical paths. Legacy attachment conversion now requires explicit migrate-attachments --apply. It writes shared records and removes converted originals. Run only after backup, on one node with matching share definitions and no concurrent writers. It may stop partway. Inspect records before retrying. Do not assume rollback of shared records when restoring the script.

Registration locks are local. They do not prevent other nodes or outside administrators changing a slot between inspection and a write. VM mapping removal requires a single matching local path. Independently verify that mappings are dedicated to one guest. Partial guest edits can require manual recovery. The preceding revision was live-tested on a standalone PVE 9.2.24 node with two SMB shares and a running VirtIO-FS VM. Live testing of the status follow-up on that node confirmed external host/VM mount drift, share startup policy changes, existing-share lifecycle, and LXC registration, attachment, runtime, detachment, enable and disable. Removal deleted the attachment but returned a nonzero exit due to a leaked Bash RETURN trap closing stdout. The lock-isolation follow-up passes 60 isolated checks; retest removal on a disposable guest. VM attachment lifecycle, share registration/removal and multi-node behavior remain unvalidated. The watcher and web application are outside this update.
