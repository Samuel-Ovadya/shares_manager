# Shares Manager CLI validation

## Run regression tests

From the repository root:

```bash
bash -n v2/pve_share_manager.sh
python3 v2/test_cli.py v2/pve_share_manager.sh
```

Run tests as a regular user on Linux using Bash and Python 3.9 or newer. The harness replaces command boundaries and paths in a temporary copy. It uses no cluster credentials. The 46 checks include the original audit scenarios with a revised guest mock that applies writes, and a concurrency barrier before the registration lock. Bash syntax was checked separately.

## Read-only pilot on a disposable node

Inspect the script before running privileged commands. Back up share definitions, credentials, attachment records and related units privately before any write. Do not run two versions concurrently.

```bash
sudo bash v2/pve_share_manager.sh list --json
sudo bash v2/pve_share_manager.sh attachments --json
sudo bash v2/pve_share_manager.sh status --json
sudo bash v2/pve_share_manager.sh status --json --probe-vms
```

The final command opts into executing /bin/cat /proc/self/mountinfo through the guest agent on configured Linux VMs with guest paths. LXC inspection uses pct exec. Check the errors array even when ok is true. The top-level flag reports command completion. A failed probe can leave individual fields unknown. The inventory is local to the node and is collected over time. It does not resolve the cluster owner.

- Check mount_state for matching, absent, conflict or unknown. service_enabled and service_active describe different facts. The latter contains the systemd state string or null.
- configured describes the guest device or bind configuration. attached additionally checks the VM mapping. runtime is the independent in-guest observation. recorded_attached is historical. Never infer runtime from those other fields.
- Disable a service and manually unmount inside a test guest. Repeat status and verify the changed fields. Check mismatched slots, guest shutdown, stale mappings, systemd failures, boot and migration before enabling automated writes.
- The script keeps combined startup and runtime actions for compatibility. Read-only inventory never reconciles drift.

## Compatibility and limits

Records are parsed as data. Review errors for unsupported legacy quoting, unknown fields, control characters or noncanonical paths. Legacy attachment conversion now requires explicit migrate-attachments --apply. It writes shared records and removes converted originals. Run only after backup, on one node with matching share definitions and no concurrent writers. It may stop partway. Inspect records before retrying. Do not assume rollback of shared records when restoring the script.

Registration locks are local. They do not prevent other nodes or outside administrators changing a slot between inspection and a write. VM mapping removal requires a single matching local path. Independently verify that mappings are dedicated to one guest. Partial guest edits can require manual recovery. No live Proxmox, pmxcfs, systemd, guest-agent or NAS testing was performed. The watcher and web application are outside this update.
