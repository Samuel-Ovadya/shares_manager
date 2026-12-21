# PVE Share Manager

Manage Synology DSM SMB3 shares on Proxmox VE hosts and expose existing share directories to LXC containers and Linux VMs using native Proxmox configuration.

**Current implementation:** root-operated per-node CLI, global desired share/attachment catalogs, local credential guard, read-only watcher, standalone guarded queue operations local/trusted status aggregation and authenticated read-only node micro API (standalone loopback live validated). Prior standalone live tests passed for the indicated features; actual multi-node writes and migration remain unvalidated.

**Approved direction:** one HA unprivileged web LXC, demand-driven authenticated node micro API, independent durable operation worker, shared pmxcfs intent and bounded results. No SSH, continuous status monitoring in the target, database, automatic repair or guest-start veto. The current periodic local observer remains until a tested migration.

## Start developing here

- [Architecture](docs/architecture.md) — canonical design and component boundaries.
- [Node API design](docs/node-api-design.md) — on-demand status and security.
- [Node API runtime and live validation](docs/node-api-runtime.md) — validated standalone API and deployment limits.
- [Development status / handoff](docs/development-status.md) — implemented features, validation, branch inventory, milestones, next tasks.
- [Commit history index](docs/commit-history.md) — historical commits and purposes.

## Technical documentation

| Document | Contents |
|---|---|
| [CLI reference](docs/cli.md) | Installation, options and lifecycle |
| [Cluster integration](docs/cluster-integration.md) | Standalone and clustered boundary |
| [Global configuration](docs/global-config.md) | Share schema, import and writer |
| [Global attachments](docs/global-attachments.md) | Desired definition and attachment actions |
| [Credentials](docs/credential-provisioning.md) | Local provisioning and replacement |
| [Share actions](docs/share-actions.md) | Explicit register/mount/unmount/remove |
| [Watcher](docs/watcher-design.md) | Observer and legacy periodic behavior |
| [Aggregation](docs/status-aggregation.md) | Read-only status aggregation |
| [Operation queue](docs/operation-queue.md) | Requests, claims and explicit execution |
| [Executor](docs/reconcile-executor.md) | Approval and safe operations |
| [Guest lifecycle](docs/guest-startup-guard.md) | Never block guest start/migration |
| [Status contract](docs/status-contract.md) | JSON v1 observed state |
| [Operations](docs/operations.md) | Recovery and troubleshooting |
| [Validation](v2/CLI-validation.md) | Historical automated and live CLI tests |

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

- v2/pve_share_manager.sh — current CLI and JSON inventory.
- v2/config_manager.py, attachment_manager.py — desired catalog validation and standalone publication.
- v2/credential_guard.py — private local credential provisioning and replacement.
- v2/watcher.py, watcher_service.py, status_aggregator.py — one-shot comparison, legacy periodic snapshot and trusted aggregation.
- v2/operation_queue.py, queue_worker.py — durable requests/results and independent worker.
- v2/startup_guard.py, startup_apply.py, share_apply.py, share_teardown.py, attachment_apply.py, attachment_startup.py — guarded lifecycle actions.
- v2/systemd/, v2/test_*.py, v2/live-*.sh — units, isolated and administrator-reviewed live test scripts.
- Earlier root-level shell scripts are retained for reference; do not mix their configuration assumptions or treat PVEUI_share_manager.sh as the new web application.

See the [feature tracker](docs/development-status.md) for exact status and outstanding tests.
