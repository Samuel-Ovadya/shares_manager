# Architecture

## Current implemented architecture

The WebApp runs in one unprivileged Alpine LXC. Browser requests go through a trusted HTTPS reverse proxy to port 8080 and require an administrator session for protected operations. Machine requests use a separate HTTPS origin forwarded to port 8081, with scoped guest tokens or enrollment proofs. Both listeners expose a minimal unauthenticated GET health endpoint. Restrict direct CT ingress to the trusted proxy. The private WebApp-to-node link uses pinned TLS and a per-node bearer credential on port 9080; legacy explicitly configured HTTP is compatibility-only.

```mermaid
flowchart TD
    Admin[Administrator browser] -->|HTTPS| Proxy[Trusted reverse proxy]
    Guest[Linux guest timer] -->|HTTPS guest token| Proxy
    Proxy -->|Private HTTP 8080| Web[WebApp browser session]
    Proxy -->|Private HTTP 8081| Machine[Machine API and bounded read queue]
    Web -->|Pinned HTTPS 9080| API[Per-node API]
    Machine -->|Pinned HTTPS 9080| API
    API -->|Unix socket| Observer[Read-only inventory broker]
    API -->|Unix socket| Reader[Dedicated guest reader]
    API -->|Unix socket| Write[Restricted write broker]
    Reader --> FS[Shared pmxcfs desired catalogs]
    Reader --> PVE[Current native guest ownership and devices]
    Observer --> PVE
    Write --> FS
    Write --> Cred[Node-local credential guard]
    FS --> Worker[Independent guarded queue worker]
    Worker --> PVE
    Worker --> NAS[Host CIFS mounts and NAS]
```

### Sources of truth and synchronization

- **Desired state:** `/etc/pve/share-manager/shares/` and `/etc/pve/share-manager/attachment-definitions/` are the cluster-wide desired catalog. Native pmxcfs transactions serialize cooperating writes; revisions are checked before publication. There is no WebApp replica of the desired catalog.
- **Node-local execution:** credentials, local share records, mounts and systemd units remain local; secrets are not replicated through the catalog or queue. The worker independently handles approved effects and eligible registration.
- **Guest policy and trust:** the WebApp stores guest token hashes and per-attachment guest mount preferences (manual/automatic, read-only, shortcut), separate from global share/attachment intent. The owner and guest instance are determined by native Proxmox evidence, not supplied by the guest. In clustered mode the pinned anchor resolves the owner and the current owner's root reader reads shared desired records and validates scope, ownership, instance, placement and mount/mapping evidence. Each response rechecks the relevant state. Standalone uses the single local node.
- **Independent guest reads:** the guest-read queue routes only the restricted read commands through currently enrolled, pinned endpoints. It does not use expiring dashboard observations, run periodic infrastructure polls or cache wanted state. The browser write gate still requires fresh dashboard evidence for dynamically enrolled nodes. A registry change during a guest read invalidates the result; unavailable or inconsistent native evidence fails closed. Existing guest mounts are preserved on configuration failure.
- **Security:** explicit enrollment checks the quorate roster and shared catalog evidence, pins the node certificate, and supports signed address changes, rotation and retirement. New mounts are restricted to approved host/guest paths. Never treat guest read-only policy as enforcement against root inside that guest.
- **Lifecycle:** explicit attach/detach, startup and share changes remain guarded; no guest-start or migration veto. Cluster migration can trigger a narrowly scoped destination mount when placement and policy permit, not automatic guest-device repair or guaranteed pre-migration mount.

See [deployment](../deploy/README.md) for installation and upgrade procedures. Live multi-node and HA validation remain outstanding; offline regression tests exercise the routing, native scope, catalog and authentication contracts.

## Historical architecture and target (2026-12-20)

The following retains the original design and component descriptions. Where future-tense implementation or TLS choices differ, the current release section above takes precedence.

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

The CLI is the execution and observation layer. Bash implements configuration and lifecycle actions; embedded Python implements structured inventory. It runs as root on the intended node. The CLI itself has no web API or remote transport. The repository now also contains a local observer, periodic snapshot service, global catalog managers and a standalone operation worker; see [implementation status](development-status.md).

### Responsibilities and storage

| Component / path | Scope and purpose |
|---|---|
| `/etc/share_manager/shares/<id>.conf` | Node-local registration, NAS address, share name and host mount point |
| `/etc/share_manager/credentials/<id>` | Node-local SMB credentials; sensitive, root-only |
| `/mnt/nas/<name>-<id>` | Default host mount point; overridable during registration |
| `/etc/pve/share-manager/attachments/<id>.conf` | Attachment definition and last recorded slot/attachment metadata; pmxcfs, cluster-visible on clustered PVE |
| `/etc/systemd/system/share-manager@<id>.service` | Node-local mount/unmount oneshot service with `RemainAfterExit=yes` |
| `/etc/systemd/system/share-attachment@<id>.service` | Node-local legacy attach/detach or newer startup-only verification unit; never a guest-start veto |
| `/etc/pve/local/lxc/<vmid>.conf` | Native LXC mount configuration (`mpN`) |
| `/etc/pve/local/qemu-server/<vmid>.conf` | Native VM device configuration (`virtiofsN`) |
| `/etc/pve/mapping/directory.cfg` | Native PVE directory mappings for VM VirtIO-FS, node and path |
| `/run/lock/share-manager/` | Host-local registration and attachment locks; not a distributed lock |

Share and attachment IDs are independent identifiers, generated by default or supplied explicitly by a control plane. A share name is the SMB export name; an attachment references a share ID, guest type and ID, relative subdirectory, and (optionally for VM inspection) guest mount path. The attachment record also stores historical slot, host path, tag and attached state. Registration by itself does not mount or attach anything.

### Data plane and control plane

- **Host:** the actual SMB3 filesystem is mounted by `mount.cifs` on the node. The NAS is the data source; the script does not proxy file traffic.
- **LXC:** `pct set` installs an `mpN` bind mount from the verified host directory to the requested absolute guest path. Guest runtime state is inspected separately from configuration.
- **VM:** `pvesh` creates a directory mapping, normally `sm` plus the first 12 characters of the attachment ID. `qm set` installs `virtiofsN` with that mapping and `cache=auto`. A compatible Linux guest must mount the device by tag inside the guest. The host attachment service does not edit guest fstab or guarantee a guest mount.
- **Startup:** systemd manages host mount and attachment services independently. Legacy attachment enablement can start its parent service. The guarded standalone startup-only operations change enablement without starting/stopping services; see [global attachments](global-attachments.md). A startup policy is not proof of a runtime mount; check both.
- **Observation:** `status --json` derives mount identity from actual mount tables, configuration from native PVE records (CLI/API fallback), and service state from systemd. Optional VM agent and TCP reachability probes extend the evidence. See [status contract](status-contract.md).

### Current deployment boundary

The attachment location is cluster-visible, but share registration, credentials, mounts, services and locks are local. The CLI checks guest ownership against the pmxcfs guest index and refuses remote or unverified guest mutations; only local guests are probed. The CLI is not a cluster scheduler: shared desired-state catalogs exist, but clustered writes, failover, distributed coordination and migration have not been validated or enabled. Mount/unmount and attach/detach cores serialize on one node-local lock, not a distributed transaction. Do not run lifecycle changes against guests on the wrong node. Native PVE state must not be overwritten by an independent assumed state model.

## 3. Approved target architecture — 2026-12-20

This section and [node API design](node-api-design.md) supersede older transport, continuous monitoring and guest-start gating proposals. See [development status](development-status.md) for the exact baseline, completed features, tests, commit references and next steps.

```mermaid
flowchart TD
    Browser[Administrator browser] --> Proxy[Operator-managed reverse proxy]\n    Proxy --> Web[Static UI + Node.js backend in one HA unprivileged LXC]
    Web -->|Authenticated HTTPS on demand| APIA[Node A micro API]
    Web -->|Authenticated HTTPS on demand| APIB[Node B micro API]
    APIA --> OA[Local read-only observer]
    APIB --> OB[Local read-only observer]
    OA --> CA[Local PVEShare CLI]
    OB --> CB[Local PVEShare CLI]
    APIA -->|Future restricted catalog and queue broker| FS[pmxcfs desired catalogs and operation queue]
    APIB -->|Future restricted catalog and queue broker| FS
    FS --> WA[Node A queue worker]
    FS --> WB[Node B queue worker]
    WA --> CA
    WB --> CB
    CA --> NAS[Synology SMB3 over Tailscale]
    CB --> NAS
    CA --> GA[Native LXC / VM configuration]
    CB --> GB[Native LXC / VM configuration]
```

### Responsibilities

| Layer | Responsibility |
|---|---|
| Web frontend | Global inventory, definitions, independent share/attachment lifecycle actions, requested and observed state, errors, explicit per-node reconciliation |
| Node.js backend | Serve the read-only dashboard and aggregate trusted node observations. Browser access control is delegated to the operator-managed reverse proxy; no application login, session store or user database. Future write authorization remains a separate design. |
| Node micro API (planned) | Small idle Python/systemd service on each PVE host, receives authenticated requests and invokes fixed local observation or, later, narrow broker functions; never a shell |
| Local observer | Existing watcher.py reads catalog and actual PVEShare CLI inventory, produces timestamped typed evidence and advisory findings |
| Local worker | Independently consumes explicit durable operations targeted to its node, validates current revisions/ownership/expiry/approval and executes through existing guarded local functions |
| CLI | Sole execution and actual-inventory source, CIFS and native PVE guest configuration; maintain standalone administrative use |
| pmxcfs | Shared desired definitions, legacy attachment records, explicit operation requests and bounded state/results; **not** live status storage |

One minimal unprivileged Alpine LXC, planned HA-managed, hosts static frontend and Node.js backend. No extra DB, Docker runtime, shared executable, SSH transport, or whole pmxcfs bind mount inside LXC. Each eligible host has its own trusted installed CLI and Python modules. NAS traffic goes directly between PVE hosts and NAS, not via the webapp.

### Two separate flows

1. **Observation (pull):** visible dashboard or explicit refresh -> backend -> node micro API -> local observer -> local CLI -> sanitized timestamped response -> backend aggregates. No periodic probes while there is no active client demand; no beaconing or periodic status writes to pmxcfs. Optional extended probes only when requested; VM-agent probes explicit opt-in and owner-local.
2. **Execution (durable queue):** operator submits intent -> backend authorization -> restricted host broker (planned) validates and publishes catalog/queue -> target node worker claims -> fresh local checks -> approved fixed operation -> fresh postcondition verification -> bounded result. The worker runs independently whether or not the UI is open. UI refreshes the affected node after completion if active. No observation-triggered repair.

### Persistence and invariants

| Path | Meaning |
|---|---|
| /etc/pve/share-manager/shares/*.json | Desired global share definitions and node assignments |
| /etc/pve/share-manager/attachment-definitions/*.json | Desired attachments and independent startup policy |
| /etc/pve/share-manager/attachments/*.conf | Existing CLI execution records, not truth of current mount |
| /etc/pve/share-manager/operations/ | Durable immutable request + bounded state/result |
| /etc/share_manager/shares/ | Actual local registration records |
| /etc/share_manager/credentials/ and credential-bindings/ | Local root-only credentials and private provisioning metadata |
| /run/pveshare-watcher/status.json | Current legacy periodic local snapshot; optional on-demand compatibility/cache later, not cluster truth |
| /run/lock/share-manager/ | Local locks, never distributed |

- Share and attachment registration, mount/attach, unmount/detach and startup enable/disable are distinct. No auto-unmount when last attachment is removed.
- Global stable IDs, canonical paths and explicit distribution (selected nodes or all eligible); owner-dependent requirements are advisory, not permission to silently change assignment.
- Actual status is exclusively obtained from CLI observations. Distinguish desired, recorded, observed, operation result, unknown, stale, conflicting and unreachable. Never infer absence from a failed or partial observation.
- **Never block guest start or migration because a mount fails.** No pre-start hook, blocking dependency or automatic guest start/stop/migration; native PVE may independently fail on its own constraints. See [non-blocking lifecycle](guest-startup-guard.md).
- Manual reconciliation only; no hidden auto-repair, no automatic retry/reroute after uncertain mutation.
- Standalone remains first-class; clustered mutations remain disabled until proven coordination, quorum and ownership race handling. No claim of multi-node live validation.

### Open design decisions (not authority to expand scope)

The exact supported HTTP implementation, TLS identity/provisioning/trust bootstrap, restricted privilege broker, node endpoint discovery and admission, cluster writer synchronization and HA/migration compatibility require design and targeted validation before delivery. Proposed read endpoints and refresh rules are in [node API design](node-api-design.md). Do not introduce SSH as an interim solution. Existing periodic watcher and queue worker are unchanged by this documentation; removal of the periodic service is a later validated migration.

## Guest control-plane availability (paired deployment)

The guest-facing 8081 listener and browser 8080 listener share one Node.js
process, but guest metadata and administrative mutations now have independent
execution lanes. The authenticated WebApp schedules a bounded ephemeral FIFO
with two workers, an eight-job backlog, and a two-second queue wait. It
does not persist or cache a configuration snapshot. Duplicate in-flight
configuration pulls for one token receive a retryable 429. Configuration
cooldown starts only after a successful authoritative response.

The pinned HTTPS node API accepts the fixed read-only
`/api/v1/guest-read` route, backed by the separate
`pveshare-guest-reader.socket` (two concurrent root broker instances,
12-second service runtime). Only resolve-guest, guest-agent-catalog and
guest-agent-config are allowed, with exact command fields and peer
credentials. No arbitrary argv, mutation dispatch, SMB secrets, or guest
execution is available. The write broker and durable operation queue retain
their existing exclusive serialization. Inventory observations remain
independent of the new reader. Identity, owner, catalog and scope checks
are revalidated before responding; unverified results are not authoritative.
The VM device list and directory mapping list require at most two native
API commands per configuration, rather than one command per attachment.

Policy editing uses identity-scoped catalog-only metadata, not a runtime
device probe. Guest runtime status is advisory and timestamped separately
from configuration contact. The guest reconciler retries one transient
configuration GET with bounded jitter; it does not retry rejected identity
or malformed snapshots or unmount due to an API failure. Neither endpoint
liveness check invokes Proxmox or the NAS. This control plane does not
transport SMB data. Existing startup ordering and forced-remount behavior
are unchanged.

## Share permissions and mount boundaries

Optional paired file_mode/dir_mode fields in the revisioned global share
definition override the legacy local values at the next host mount. Mode
updates use the existing authenticated write route, compare-and-swap
publication and cluster transaction lock. Existing definitions without
these fields continue using their local registration modes. No live chmod,
remount or guest restart is triggered by saving the fields. Host mount
preflight requires the managed /mnt/nas root, safe ancestors, an empty
mount target and verified catalog identity. Guest paths for new attachments
are limited to /mnt descendants; unsafe legacy records remain available
for cleanup rather than being silently removed. The guest reconciler
continues its stricter local root and mount ownership checks.
