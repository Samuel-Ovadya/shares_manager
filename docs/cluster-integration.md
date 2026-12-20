# Cluster integration design

## Agreed direction

- Single minimal unprivileged Alpine LXC, Node.js backend and prebuilt static frontend; no extra database or Docker runtime.
- One global share ID, registered on all eligible nodes by default; selected-node restriction remains possible.
- Local credentials provisioned securely to eligible nodes; no plaintext credentials in pmxcfs, requests, status or logs. Offline nodes are not ready until provisioned.
- Independent per-node manual, always (startup enabled), and on-demand policies. Mounts may be explicitly requested regardless of guest use. Last attachment removal never implies host unmount.
- Actual state comes exclusively from the CLI, with observed timestamps, ownership, errors and unknown/stale values. External drift is reported, not automatically reconciled. An explicit web UI Reconcile node action previews and queues a repair for one selected node; the node executor checks fresh state, revisions, ownership and safety before performing authorized actions. No implicit repair on other nodes; see the watcher design.
- Structured per-target cluster queue, with authenticated restricted writer and status/provisioning interfaces. No unrestricted shell or whole /etc/pve mount into the web LXC.
- Share Manager observes host share identity, attachment dependencies and readiness independently of guest startup and migration. Missing or failed mounts never authorize Share Manager to veto guest start or migration. Explicit node operations may prepare dependencies; no pre-start hook or blocking dependency is introduced. Native mapping, migration and HA behavior require separate testing. See [non-blocking startup and migration](guest-startup-guard.md).

## Standalone and clustered deployments

Standalone PVE is a supported primary mode, not a workaround. The CLI and watcher must work on one node without a Corosync configuration or cluster membership. In standalone mode pmxcfs still stores local definitions; no inter-node coordination, quorum gating based on Corosync, or migration scheduler is required. In a clustered deployment, cluster-wide updates and migration readiness require the appropriate additional coordination. Mode detection must not confuse a standalone node with a cluster that has lost quorum.

The future node installer must install a verified local CLI and watcher on every eligible node, validate versions, safely migrate existing service executable paths, and report per-node readiness including credentials and dependency findings. A symlink on one node does not provision other nodes. No shared executable or dependency on another node is assumed. Nodes lacking dependencies are reported as not ready; this is advisory and does not enforce migration or guest startup.

## Intended boundaries

pmxcfs holds global share definitions, node assignments, attachment definitions, explicit operation requests and bounded results. Local records, credentials, units, journal and live snapshots stay on the host. The watcher consumes requests scoped to its node, checks configuration revision, expiry, ownership, and authorization, then invokes the CLI with validated argv. It verifies real state after a mutation. On ambiguous interruption, inspect state rather than blindly replay. Queue writes and claims require a proven cluster synchronization strategy; no local flock used as a distributed lock.

A Python watcher on each PVE node is planned, initially read-only, with independent queue processing and observation. No extra runtime on nodes is expected. Suggested initial intervals: queue 2 seconds, standard inventory 10 seconds, extended probes 30 seconds (to benchmark).

## Implemented first slice

- Optional strict explicit IDs for registration, preserving auto-generated defaults.
- Additive structured resource IDs in mutation envelopes.
- Ownership index from /etc/pve/.vmlist; skip remote/unknown probes and fail closed for guest lifecycle mutations.
- Shared local core lock for mount/unmount and attach/detach; intentionally not held across systemctl calls which invoke the CLI again.

## Global configuration foundation

The [global schema and configuration manager](global-config.md) validate global share records and preview adoption of existing local registrations without writing files or modifying mounts. Existing IDs and mount paths are preserved; imported assignments are initially scoped to the observed node. The restricted standalone writer publishes reviewed definitions with expected revision checks and local serialization. Clustered writes fail closed until a distributed lock is verified. Standalone pmxcfs create-only publication and read-back passed in administrator-provided live output. See [watcher design](watcher-design.md): the standalone one-shot observer passed live validation. Periodic service and local snapshot passed initial live startup/publication; repeated polling and restart are still unverified. The [operation queue design](operation-queue.md) specifies independent targeted submissions and a read-only reconciliation preview before any execution.

## Next slices and limitations

Clustered configuration writing, cross-node queue coordination and remote secret delivery remain unimplemented; the periodic watcher service is deployed on the standalone test node only. Local locking does not serialize all registration, service policy, removal and migration transitions; distributed mutation locking and ownership recheck/coordination remain necessary. Existing share removal refuses if any global attachment definition references that ID, including remote definitions; assignment removal needs an explicit safe contract. Existing orphaned guest and migration handoff cleanup need a dedicated design. VM mappings currently only support the existing local mapping semantics, not multi-node mapping mutation. Standalone live checks on December 20, 2026 passed for this slice; see [validation results](../v2/CLI-validation.md). Live cluster tests and boot/migration/failover validation remain required for clustered production use.
