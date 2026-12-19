# Operations and troubleshooting

## Prerequisites

- Proxmox VE host with root access, working systemd and pmxcfs, Bash, Python 3, standard Linux utilities (including flock, realpath, findmnt and mountpoint), cifs-utils and psmisc.
- Network connectivity from the intended node to the authorized DSM SMB3 export (Tailscale or another configured network). The CLI does not configure Tailscale or DSM.
- SMB credentials with the permissions actually required; a successful mount is not proof of permission to write, especially inside an unprivileged LXC.
- For VM attachments, PVE directory mapping and VirtIO-FS support, plus a compatible guest. Guest agent is only needed for optional runtime inspection.
- Some mutation paths install missing cifs-utils, psmisc or Python via apt-get; prefer provisioning these beforehand. JSON requires Python before dispatch.

## Deployment and upgrade

Install the reviewed script as a root-owned executable at a stable path. Existing systemd units use the absolute executable path captured during unit creation. Before an upgrade, inspect the relevant unit with `systemctl cat UNIT` and update that executable in place. Do not relocate it while units still reference the old path. Back up the old version and sensitive configuration first. Do not run different script versions concurrently.

Run `bash -n v2/pve_share_manager.sh` in the checkout, and run isolated tests unprivileged before deployment. See [validation](../v2/CLI-validation.md).

## Backup and configuration handling

Back up privately, with appropriate permissions, at minimum:

- `/etc/share_manager/` including registrations and SMB credential files (contains secrets).
- `/etc/pve/share-manager/attachments/` and relevant native PVE guest and directory mappings.
- Related share/attachment systemd unit definitions and unit enablement state.
- The currently installed executable.

Node-local share directories and files are protected (directory mode 0700; configuration and credentials mode 0600). Never commit or paste credentials or backups into logs, chat or Git. Do not change pmxcfs permissions as if it were an ordinary local filesystem. Definitions are parsed as data rather than sourced as shell code. Legacy records with unexpected syntax or fields may be rejected.

Legacy attachment conversion is a write operation: `pve_share_manager.sh migrate-attachments --apply`. Run on one intended node only, after backing up shared records and verifying the share definitions needed for conversion. It creates new records and removes migrated originals, and may stop partway through. Inspect before retrying; an executable rollback does not restore changed records.

## Safe operating sequence

1. Inventory shares and attachments, confirm owner node, actual mount identity, guest configuration and consumers.
2. Register without mounting/attaching if changes need review.
3. Mount the host share before creating a guest attachment. Select only existing subdirectories within it.
4. Prefer stopped disposable guests for configuration testing. For a running VM, coordinate guest unmount and shutdown before removing its device. Do not assume hotplug.
5. After changes, run status and independently verify native config and runtime.
6. For removal, detach/remove all registered attachment definitions first, coordinate workloads, then remove the host share. The manager preserves the local mount directory and NAS contents. Only remove an empty, verified unmounted local directory manually if desired.

Never treat `--yes` as force. Avoid lazy unmount unless its deferred cleanup semantics are explicitly acceptable. Normal busy unmount failures should be investigated rather than bypassed. Interactive unmount may offer to terminate processes; noninteractive operation does not terminate them.

## Diagnostics

Replace the example values with observed IDs and paths. All commands in this block are inspection only; optional guest probes use the trusted guest agent.

```bash
pve_share_manager.sh --json status --probe-vms --check-connectivity
findmnt -t cifs -o TARGET,SOURCE,FSTYPE
systemctl show "share-manager@${SHARE_ID}.service" -p LoadState -p UnitFileState -p ActiveState
systemctl show "share-attachment@${ATTACHMENT_ID}.service" -p LoadState -p UnitFileState -p ActiveState
pct config "$CTID"
qm config "$VMID"
pvesh get /cluster/mapping/dir --output-format json
```

| Symptom | Check / response |
|---|---|
| NAS reachable but share absent | TCP success is not SMB authentication. Inspect service logs, credentials, export permissions and actual mount error. |
| Mounted but service inactive or disabled | Can be a manual mount; startup policy and runtime are independent. |
| Attachment enabled but parent share disabled | A dependency can start a disabled parent service; disabling attachment does not necessarily stop parent. |
| Stopped LXC gives probe unavailable | Expected current behavior; runtime is unknown, not a proven configuration failure. |
| VM configured but runtime absent/unknown | Verify VM device/mapping, guest agent availability, compatible driver and guest mount by exact tag. |
| Mount/slot conflict | Stop changes; identify the actual device/mount and its consumers. Do not remove another workload's configuration. |
| Directory mapping or guest update partly succeeds | Inspect native configuration and dedicated mapping before retrying. A failed action may have created a mapping or changed a slot. Do not blindly delete mappings. |
| Service failed or missing | Inspect unit state, executable path and relevant journal; absence alone may be normal for a manually attached resource. |
| LXC access denied despite mount | Check NAS account permissions, CIFS mode/ownership and container UID/GID mapping. Do not loosen global filesystem permissions as a workaround. |

The script verifies identity before mounting/unmounting/attaching and uses host-local locks for registration and attachment changes. These protections do not cover concurrent administrators, other nodes, or external native PVE edits. In failure cases preserve records and credentials until the actual state is understood. Restore only known-good configuration with a coordinated rollback; never use a blanket recursive delete against a mount directory.

## Production readiness

Live tests establish the workflows listed in [validation](../v2/CLI-validation.md) on one standalone node. Before cluster production use, test cross-node ownership, migration, reboots and service ordering, permissions, credential rotation, drift/conflicts and recovery under network failure. The planned watcher and web/backend are not yet deployed.
