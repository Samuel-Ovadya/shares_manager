# PVE Share Manager

Manage Synology DSM SMB3 shares on Proxmox VE hosts and expose existing share directories to LXC containers and Linux VMs using native Proxmox configuration.

**Current implementation:** a root-operated, per-node CLI with an interactive menu, JSON inventory, host mount management, and attachment lifecycle management. The one-shot node watcher passed standalone live validation; its read-only periodic systemd service and first local snapshot passed initial live validation (repeat polls pending). Standalone operation queue metadata passed live validation; one-shot read-only preview worker passed live validation; its background unit is implemented, pending live service validation. Mutating execution and datacenter-wide UI/backend remain planned.

## Documentation

| Document | Contents |
|---|---|
| [Architecture](docs/architecture.md) | Current components, persistence, data flows and target datacenter architecture |
| [CLI reference](docs/cli.md) | Installation, options, examples and lifecycle semantics |
| [Cluster integration design](docs/cluster-integration.md) | Target architecture and staged cluster readiness |
| [Global config schema](docs/global-config.md) | Validator, catalog, import preview and restricted standalone writer |
| [Watcher design](docs/watcher-design.md) | Planned read-only observer, drift decisions and migration readiness boundaries |
| [Operation queue design](docs/operation-queue.md) | Proposed targeted requests, claims, reconciliation preview and staged execution |\n| [Reconciliation executor design](docs/reconcile-executor.md) | Proposed approval contract, guarded CLI actions and execution safety |\n| [Status contract](docs/status-contract.md) | JSON schema v1, observed state, errors and integration guidance |
| [Operations](docs/operations.md) | Prerequisites, safe operation, recovery, backups and troubleshooting |
| [Validation](v2/CLI-validation.md) | Automated and live PVE tests, known limits and remaining coverage |

## Start here

Run on the intended Proxmox node as root. Review the script before installation. Use a stable executable path: generated systemd units store its absolute path.

```bash
# From a checkout, for a NEW installation only:
install -m 0755 v2/pve_share_manager.sh /usr/local/sbin/pve_share_manager.sh
pve_share_manager.sh --help
pve_share_manager.sh --json status
pve_share_manager.sh --json status --probe-vms --check-connectivity
```

For existing installations, update the same executable referenced by existing service units, after backing up the executable and configuration. See [operations](docs/operations.md). The last command explicitly queries trusted Linux guest agents and TCP port 445 on registered NAS hosts. Inventory does not mount or attach shares.

## Repository layout

- `v2/pve_share_manager.sh` — current CLI and embedded inventory implementation; use this version for new development.
- `v2/config_manager.py` — global share schema validator, catalog reader, import preview and standalone configuration writer.
- `v2/test_config_manager.py` — isolated schema, import and writer tests.
- `v2/watcher.py` — initial read-only node observer and desired/actual comparison.\n- `v2/test_watcher.py` — isolated watcher tests.\n- `v2/watcher_service.py` and `v2/systemd/pveshare-watcher.service` — periodic read-only service and transient local snapshot.\n- `v2/test_watcher_service.py` — scheduler, failure and snapshot tests.\n- `v2/operation_queue.py` — standalone metadata-only reconciliation preview queue.\n- `v2/test_operation_queue.py` — queue validation, CAS and publication tests.\n- `v2/queue_worker.py` and `v2/systemd/pveshare-queue-worker.service` — standalone read-only preview consumer with persisted claims.\n- `v2/test_queue_worker.py` — preview worker and planner tests.\n- `v2/test_cli.py` — isolated Linux regression tests; run unprivileged.
- `share_manager.sh`, `PVE_share_manager.sh`, `PVEUI_share_manager.sh` — earlier implementations, retained for reference. Do not mix their configuration assumptions or treat `PVEUI_share_manager.sh` as a web application.

## Project status

Host SMB lifecycle, LXC attachments and VM VirtIO-FS configuration have passed live tests on a standalone PVE node. The cluster CLI foundation additionally passed standalone live tests for explicit IDs, ownership, independent mount lifecycle, VM attachment lifecycle and local lock enforcement. Standalone operation is supported without Corosync; actual multi-node behavior remains unvalidated. Existing Linux VM mount observation has also passed. Global standalone configuration publication and read-back passed without changing observed existing mounts or VM attachments; clustered writes remain disabled. Multi-node orchestration, boot/reboot ordering and cluster failover remain to be validated. No files on the NAS need to be created or deleted by the manager to register or remove definitions.
