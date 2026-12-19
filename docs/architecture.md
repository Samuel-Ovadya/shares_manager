# Architecture

## 1. Objective

Provide a datacenter-level manager for SMB shares on a Synology DSM NAS reachable from Proxmox nodes (for example over Tailscale). Administrators should be able to register shares, mount/unmount them, enable/disable startup, register attachments to LXC and VM guests, and inspect actual state rather than relying on the last requested operation.

## 2. Current architecture (implemented)

```mermaid
flowchart TD
    Admin[Root administrator] --> CLI[v2 CLI and interactive menu]
    CLI --> Records[Node-local share records and credentials]
    CLI --> Attachments[pmxcfs attachment definitions]
    CLI --> Units[Node-local systemd services]
    Units --> CLI
    CLI --> CIFS[Host CIFS mount]
    CIFS --> NAS[DSM SMB3 server]
    CLI --> PVE[Native PVE CLI and directory mapping API]
    PVE --> LXC[LXC bind mount configuration]
    PVE --> VM[VM VirtIO-FS device configuration]
    CIFS --> LXC
    CIFS --> VM
    CLI --> Observe[Live inventory: mount tables, config, unit state, optional probes]
    Observe --> Admin
```

The CLI is the execution and observation layer. Bash implements configuration and lifecycle actions; embedded Python implements structured inventory. It runs as root on the intended node. There is no daemon, web API, UI, database or remote command transport in v2.

### Responsibilities and storage

| Component / path | Scope and purpose |
|---|---|
| `/etc/share_manager/shares/<id>.conf` | Node-local registration, NAS address, share name and host mount point |
| `/etc/share_manager/credentials/<id>` | Node-local SMB credentials; sensitive, root-only |
| `/mnt/nas/<name>-<id>` | Default host mount point; overridable during registration |
| `/etc/pve/share-manager/attachments/<id>.conf` | Attachment definition and last recorded slot/attachment metadata; pmxcfs, cluster-visible on clustered PVE |
| `/etc/systemd/system/share-manager@<id>.service` | Node-local mount/unmount oneshot service with `RemainAfterExit=yes` |
| `/etc/systemd/system/share-attachment@<id>.service` | Node-local attach/detach oneshot service requiring and ordered after the parent share service |
| `/etc/pve/local/lxc/<vmid>.conf` | Native LXC mount configuration (`mpN`) |
| `/etc/pve/local/qemu-server/<vmid>.conf` | Native VM device configuration (`virtiofsN`) |
| `/etc/pve/mapping/directory.cfg` | Native PVE directory mappings for VM VirtIO-FS, node and path |
| `/run/lock/share-manager/` | Host-local registration and attachment locks; not a distributed lock |

Share and attachment IDs are independent generated identifiers. A share name is the SMB export name; an attachment references a share ID, guest type and ID, relative subdirectory, and (optionally for VM inspection) guest mount path. The attachment record also stores historical slot, host path, tag and attached state. Registration by itself does not mount or attach anything.

### Data plane and control plane

- **Host:** the actual SMB3 filesystem is mounted by `mount.cifs` on the node. The NAS is the data source; the script does not proxy file traffic.
- **LXC:** `pct set` installs an `mpN` bind mount from the verified host directory to the requested absolute guest path. Guest runtime state is inspected separately from configuration.
- **VM:** `pvesh` creates a directory mapping, normally `sm` plus the first 12 characters of the attachment ID. `qm set` installs `virtiofsN` with that mapping and `cache=auto`. A compatible Linux guest must mount the device by tag inside the guest. The host attachment service does not edit guest fstab or guarantee a guest mount.
- **Startup:** systemd manages host mount and attachment services independently. Enabling an attachment starts its required parent service even when the parent's startup policy is disabled. A startup policy is not proof of a runtime mount; check both.
- **Observation:** `status --json` derives mount identity from actual mount tables, configuration from native PVE records (CLI/API fallback), and service state from systemd. Optional VM agent and TCP reachability probes extend the evidence. See [status contract](status-contract.md).

### Current deployment boundary

The attachment location is cluster-visible, but share registration, credentials, mounts, services and locks are local. The CLI is not a cluster scheduler: guest ownership, remote execution, shared desired state, failover, concurrent cross-node changes and migration are not coordinated. Do not run lifecycle changes against guests on the wrong node. Native PVE state must not be overwritten by an independent assumed state model.

## 3. Target datacenter architecture (planned)

```mermaid
flowchart TD
    A[Administrator] --> UI[Datacenter web UI]
    UI --> API[Backend and control API]
    API --> Intent[Cluster-wide desired configuration]
    API --> Exec[Authorized node command dispatch]
    Exec --> CLI1[Existing CLI on owner node]
    Exec --> CLI2[Existing CLI on other nodes]
    CLI1 --> NAS[DSM NAS]
    CLI2 --> NAS
    W1[Node watcher] --> CLI1
    W2[Node watcher] --> CLI2
    W1 --> State[Timestamped observed state]
    W2 --> State
    State --> API
```

Four logical building blocks: the UI, backend/control plane, per-node watcher and the existing CLI. NAS and PVE are infrastructure. The UI and backend may be deployed together or separately; hosting on one or several nodes is undecided. The watcher is deferred; no implementation is introduced by this documentation.

### Proposed integration boundaries

1. The backend accepts authorized intent (define, mount, enable, attach, disable, remove), determines the responsible node and dispatches a validated CLI operation. It records requested outcomes separately from observed reality.
2. A node watcher periodically invokes the CLI inventory, reports node, timestamp, schema version, fields and probe errors, and never infers success from last requested actions. Initial integration should be observation-only; any automated reconciliation needs an explicit policy and safety design.
3. The UI presents each share's host mount, startup policy, guest configuration and guest runtime independently, including unknown/conflicting/stale states. It does not turn an absent or unprobed field into a healthy state.
4. Cluster-wide desired configuration should reference protected per-node secrets, not distribute plaintext credentials via pmxcfs. Define owner-node routing, RBAC, authenticated communication, audit events and stale-state handling before exposing remote mutation endpoints.

### Decisions still open

- Authoritative global configuration schema and storage, per-node share IDs and mount path consistency.
- Credential provisioning, rotation and access boundaries; no plaintext secrets in status payloads or logs.
- Backend hosting/high availability, command transport, service account and authentication model.
- Poll frequency, timeouts, concurrency, stale data handling and node connectivity failures.
- Guest migration, directory mappings across nodes and ordering relative to guest startup/shutdown; cross-node locking and recovery.
- Whether automatic reconciliation should exist at all, and how to prevent unintended mounts or detachments.

Do not treat planned components or their interfaces as implemented contracts. The current supported integration surface is the CLI and its [JSON inventory](status-contract.md).
