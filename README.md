# PVE Share Manager

Manage Synology DSM SMB3 shares on Proxmox VE hosts and expose existing share directories to LXC containers and Linux VMs using native Proxmox configuration.

**Current implementation:** root-operated per-node CLI, global desired share/attachment catalogs, local credential guard, on-demand pinned-HTTPS node API, independent guarded queue worker, and a lightweight WebApp with live observed-state controls, guarded automatic registration and explicit mount/attachment actions. Standalone installation, metadata/queue smoke, disposable LXC and VM lifecycle tests, and WebApp attachment/share deletion have been validated by the operator. A clean install at the final revision and real multi-node validation remain outstanding.

**Architecture:** one unprivileged WebApp LXC with administrator password sessions, separate browser and machine listeners, pinned HTTPS to each enrolled node, durable queue, and shared pmxcfs desired-state catalogs. Network access and HTTPS reverse proxy ingress are restricted by the operator. No SSH, continuous NAS/VM probing, database, automatic mount/device repair or guest-start veto. HA and actual multi-node effects are not live-validated.

## Fresh installation — WebApp and node services

Run on a clean Proxmox node as root. Install Git from the distro repositories if missing.
Review the [deployment guide](deploy/README.md), then:

```bash
git clone https://github.com/Samuel-Ovadya/shares_manager.git
cd shares_manager
bash deploy/install.sh
```

Accept the WebApp defaults of **256 MiB RAM / 2 GiB disk / 1 core**. Lower RAM options remain available for constrained environments, but are not recommended without monitoring resource pressure.
The installer bootstraps an unprivileged Alpine CT, installs host services, creates the pinned anchor identity, and configures administrator authentication. Supply exact HTTPS origins for browser and machine ingress. No automatic smoke or enrollment requests are sent; verify the services and browser login using the deployment guide. Direct CT HTTP is for the trusted reverse proxy only. Additional nodes enroll explicitly. Cluster mode is experimental.

## Migrate standalone to a cluster

The experimental [two-phase migration procedure](deploy/README.md#convert-standalone-to-the-first-node-of-a-new-cluster-experimental) converts the existing standalone node into the first node of a newly created Proxmox cluster. It preserves the existing WebApp LXC, catalogs, local credentials, guest configuration and mounts. The procedure does not support joining that standalone node to an already existing cluster. Real multi-node behavior is not validated yet.

## Using the WebApp

- Create a share definition, assign nodes and provision SMB credentials. The worker registers eligible shares automatically.
- Mount/unmount from live status; choose Always, Manual or Auto per assigned node. Select a guest by name/ID, choose allowed nodes and create an attachment; missing share assignments and credentials are handled by the setup flow.
- Attach/detach and toggle startup separately. Auto/Always can mount the dependency before explicit attach; Manual requires a separate mount. On standalone, attaching a running guest offers an explicitly approved graceful shutdown/attach/start, or a non-disruptive deferred VirtIO-FS VM device. Pending VM configuration activates on a full stop/start and can be cancelled before activation. LXC deferred staging is not enabled until native hotplug behavior is validated; declining shutdown saves desired intent for manual attachment while stopped. Clustered power operations remain disabled. Linux VM Guest setup provides the verified tag, manual mount, optional systemd fstab entry and desktop link; no guest commands are executed by the manager.
- Remove an attachment, including any startup unit and device configuration; an already-detached definition can be removed without shutting down the guest. Delete a share after removing attachments, unmounting and disabling startup. No NAS files are deleted.
- Existing deployments should follow the version-specific update steps in the deployment guide. Do not clean or reinstall a working deployment just to change branches.

## Optional Linux VM guest agent

Install once inside a Linux VM to pull only its own attachment configuration over
HTTPS and reconcile VirtIO-FS guest mounts using a systemd oneshot timer. Enabled
explicitly on a separate guest-only listener (8081), with per-VM revocable tokens.
The guest reads cluster-wide desired attachment state from the verified current owner; it does not depend on an open dashboard. Clustered guest synchronization is regression-tested in simulation, not live-validated. The existing manual Guest setup remains available. See
[guest-agent setup](guest-agent/README.md) and [deployment](deploy/README.md#optional-linux-vm-guest-agent).

## Start developing here

- [Architecture](docs/architecture.md) — canonical design and component boundaries.
- [Deployment and operations](deploy/README.md) — current secure installation and operations.
- [Node API runtime and live validation](docs/node-api-runtime.md) — historical read-only TLS pilot.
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

## CLI-only installation (advanced)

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
- The supported entry points are `deploy/install.sh` for the WebApp and node services, and `v2/pve_share_manager.sh` for the node CLI.

See the [feature tracker and live validation record](docs/development-status.md) for exact status and outstanding tests.

