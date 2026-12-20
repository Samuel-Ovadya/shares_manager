# Shares Manager CLI validation

## Isolated regression tests

From the repository root, on Linux, as a regular (not root) user:

```bash
bash -n v2/pve_share_manager.sh
python3 v2/test_cli.py v2/pve_share_manager.sh
```

The harness replaces command boundaries and configuration paths in a temporary copy. It uses no cluster credentials. The current 80 checks include the original 60 plus explicit-ID, structured resource identity, remote/unknown guest ownership and common local core lock checks. The harness mocks guest ownership and applies native guest writes, and includes a concurrency barrier before the registration lock. Bash syntax is checked separately. These are isolated checks, not an end-to-end PVE cluster test.

## Cluster CLI foundation validation

On December 20, 2026, the Bash syntax check and expanded isolated Python harness completed with 80 PASS and zero gaps.

The following standalone live tests were subsequently run by the administrator on a checked SHA-256 revision:

```
7df03ad88f9f9a2f4eef20d857770852f1f4c73689c6e2cbe97fa263efa6aaaa
```

| Live test | Result |
|---|---|
| Download integrity and syntax | SHA-256 matched; Bash syntax passed |
| Existing installation and upgrade | Replaced executable at existing service path with backup; CLI status continued to work |
| Standalone PVE inventory and ownership | Local owner resolved without Corosync; actual host CIFS identity, NAS connectivity, existing VM mapping and guest runtime remained matching |
| Explicit share registration | Supplied ID and structured resource identity preserved; registered without mounting or enabling |
| Independent host mounting | Mount without CT/VM attachments verified; normal unmount and registration removal succeeded |
| Explicit attachment registration | Supplied ID and structured resource identity preserved on disposable stopped diskless VM; local ownership and registered-but-detached state verified |
| VM device lifecycle | VirtIO-FS device and mapping verified; detach retained definition, then definition removed and test VM destroyed |
| Local core locking | An explicitly held infrastructure lock blocked an independent mount operation; after release, the existing mount was verified and the command returned success without remounting |
| Preservation of existing workloads | Pre-existing share remained mounted and enabled; existing VM mount remained matching |
| Partial observations | Another detached VM definition returned unknown guest runtime and one unavailable guest-agent probe warning; overall inventory completed successfully. That unrelated definition was left untouched. |

All planned standalone live checks for this slice passed. Results are based on administrator-provided terminal output rather than independent access to the node. Remote ownership rejection was tested in the isolated harness only, not on a real second node. Migration, HA, cross-node locking, reboot ordering and distributed configuration remain unvalidated. The earlier live validation record below applies to the stated earlier SHA.

## Live validation record

Tested December 19, 2026 on a standalone Proxmox VE 9.2.24 node. Script SHA-256 for the validated CLI revision:

```
bc44ffeaba62b799450a242a2c16fe293fa753ac0005bc430a4a4ad43a5e99c2
```

All three final live suites completed successfully. Results summarized from administrator-provided terminal output; no credentials or real site identifiers are recorded here.

| Area | Evidence/result |
|---|---|
| Host inventory | Two actual CIFS mounts identified correctly; optional TCP connectivity and service states verified |
| External host drift | Manual host unmount changed state from matching to absent; direct systemd enable/disable reflected independently of activity |
| External VM drift | Existing trusted Linux guest agent detected exact VirtIO-FS tag and discovered path without registered guest path; manual guest unmount produced absent; remount restored matching |
| Existing share lifecycle | CLI unmount, enable/start, disable/stop and manual mount all verified |
| Disposable LXC lifecycle (19-stage combined regression suite) | Alpine CT creation, separate registration, native bind configuration, guest start/runtime matching, detach/runtime absent, enable/disable, removal, cleanup and restoration passed |
| Disposable VM configuration lifecycle (14-stage suite) | Stopped diskless VM, registration, mapping/device create, repeat attach, detach/mapping cleanup, repeat detach, enable/disable, remove definition, restore host share and destroy test VM passed |
| Share registration lifecycle (15-stage suite) | Register-only, credential protection, duplicate rejection, mount/unmount, enable/disable, remove enabled share, verify config/credentials/unit/unmount cleanup and empty local directory cleanup passed |
| Removal regression | Former leaked Bash RETURN trap closed stdout and returned error despite removal; subshell-scoped lock fix passed the live remove-attachment regression with exit 0 |
| Final global status | No reported probe errors in final inventories; pre-existing VM mount remained matching, disposable resources removed, test share intentionally unregistered after registration suite |

The disposable VM test was host-side only: the VM did not boot a guest OS. Actual in-guest VM mount detection was tested separately against an existing Linux VM. A stopped container returned runtime unknown and a pct exec probe warning, as expected with the current implementation. Host template extraction and NAS directory access failures encountered during initial test setup were environmental; the completed tests used an available Alpine template and an existing share root, without creating NAS files.

### Measured inventory timings

Observed on that node, with a small inventory; these are individual measurements, not a performance guarantee.

| Operation | Wall time |
|---|---:|
| Status before direct config/mapping optimization | 2.652 s |
| Status after optimization | 0.156 s |
| Status with VM probe | 1.403 s |
| Status with VM and connectivity probes | 1.705 s |

Direct local config and directory mapping reads avoid repeated PVE CLI startup; native fallbacks and per-invocation probe caching remain available.

## Read-only pilot

Inspect the script before running privileged commands. Back up share definitions, credentials, attachment records and related units privately before writes. Do not run two versions concurrently.

```bash
sudo bash v2/pve_share_manager.sh list --json
sudo bash v2/pve_share_manager.sh attachments --json
sudo bash v2/pve_share_manager.sh status --json
sudo bash v2/pve_share_manager.sh status --json --probe-vms --check-connectivity
```

The final command explicitly opts into executing /bin/cat /proc/self/mountinfo through trusted Linux VM agents. LXC inspection uses pct exec. Inspect errors and nullable fields even when ok is true. Inventory is read-only and does not reconcile drift. See [status contract](../docs/status-contract.md).

## Remaining coverage / limits

- Clustered/multi-node behavior, guest owner routing, shared record concurrency, migration and failover.
- Real boot/reboot ordering and startup dependency interaction with guests.
- Fresh bootable disposable VM, guest-side persistent mount workflow and running-guest hotplug.
- Existing share overwrite/credential rotation, multiple subdirectories and overlapping guest mount configurations.
- Live failure injection (NAS outage, mount conflict, unavailable agents, partial PVE updates and rollback), in addition to isolated regression checks.
- Authorization, polling, stale-state handling and remote command transport for the future backend/watcher.

Records are parsed as data; explicit legacy conversion requires a backup and one writer, and may stop partway. Local locks cannot prevent other-node or outside admin changes. VM mapping removal requires matching local identity; independently verify mapping ownership. Partial edits require manual inspection before retrying. See [operations](../docs/operations.md).

The watcher and web application remain outside the current implementation.
