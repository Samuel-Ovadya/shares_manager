# Guest startup guard — design before implementation

Status: proposed for the standalone milestone following PR #5. No runtime hook is installed by this document.

## Problem and scope

The existing per-attachment systemd unit verifies persistent PVE device and SMB mount state but cannot independently prevent a guest start. A configured LXC bind mount or VM VirtIO-FS device can point at an ordinary host directory when the NAS mount is missing. Guest startup must not silently proceed in that condition.

Use the Proxmox guest `hookscript` pre-start phase, which supports rejecting a start with a nonzero exit status. See the upstream [guest hook example](https://github.com/proxmox/pve-docs/blob/master/examples/guest-example-hookscript.pl). Use a stable snippet volume ID and a small executable wrapper invoking the root-owned node guard. Do not store the executable on the SMB share it protects.

First release applies only to explicitly enrolled standalone guests, with no change to running guests or unrelated guest configuration. Clustered, ambiguous or unavailable ownership evidence fails closed for enrolled guests. HA starts, live migration and destination preparation are separate milestones; no claim that all migration paths invoke the same hook.

## Desired/actual logic

- Derive current owner and guest type from the local verified PVE roster; use VMID, not a remembered node name.
- Verify the desired attachment catalog, legacy execution records and actual PVE device independently. A startup-disabled attachment can still have a persistent PVE device, so its mount dependency must be checked too.
- An attached desired record must have an identity-matching execution record and exactly one correct current device (LXC host path and guest path, VM directory mapping and local path).
- A detached desired record must not leave a managed device behind. Unknown or conflicting legacy records for this guest require explicit adoption/reconciliation, not silent repair. Do not accidentally approve untracked managed paths or mappings.
- Check global share assignment, local registration identity, exact mount source, filesystem type, mount root, and path containment; fail on foreign/absent mount or ambiguity. Do not probe NAS, guest agent, or traverse a stalled network filesystem in the pre-start critical path. A matching mount is not a guarantee of future NAS availability.
- Treat unknown, inconsistent or changing evidence as blocked. Do not modify mount state, guest configuration, credentials, registration or desired definitions from the hook.
- A forced / always-mounted share can satisfy the same check even without an attachment startup unit. Manual/on-demand policy alone is not proof that the mount exists. On-demand preparation will be a separate explicit node action, not an implicit reconciliation by the guard.

## Execution and trust boundaries

Read local pmxcfs current config, roster and mount table without executing a shell record, acquiring PVE guest locks, or calling guest mutation or status APIs inside the PVE startup critical section. Reuse existing validated formats and strict parsing; reject unknown syntax rather than fall back to a potentially locking CLI. Take existing manager locks non-blockingly in their established order; a busy manager returns a retryable rejection instead of waiting for a PVE lock. Recheck the relevant evidence before success. Scope checks to the current guest while failing safely if catalog integrity cannot be established. Set bounded input sizes and execution timeout. Use structured, non-secret reason codes and a readable hook error.

An operative hook runs only in pre-start. Other known lifecycle phases must be no-ops and must not prevent stop/cleanup. The hook does not change existing systemd attachment policy. Per-guest opt-in installation requires verified snippet storage with a root-owned executable and no existing conflicting hookscript; the application never replaces an existing hook automatically. Never enable snippets on arbitrary storage automatically. In a future cluster every eligible node must have an identical verified hook artifact and node executable before enrollment; a missing artifact must not be interpreted as readiness.

Read-only preview returns node, VMID, type, eligibility, verified dependencies, and explicit reasons. Later the watcher/API can surface missing enrollment and startup guard drift. WebUI enrollment/unenrollment will be explicit queued operations with approval and revision checks; standalone manual controlled live test comes first.

## Validation plan

1. Implement pure parsers and a bounded local pre-start verification entry point; unit tests for correct state, missing mount, foreign mount, removed/incorrect device, missing mapping, non-owner, malformed records, pending device changes, unmanaged legacy references, and busy locks.
2. Confirm the node's snippets storage and existing hook settings; install only the pinned wrapper on an available trusted local snippet storage. Do not overwrite existing hooks or edit storage config without operator approval.
3. Test an explicitly disposable guest and share on standalone PVE: positive read-only guard check, negative guard check, actual pre-start rejection (no production guest or share changes). Confirm cleanup preserves original state. Live start success, if tested, uses a disposable guest only.
4. Add explicit enrollment and watcher visibility with targeted tests. Cluster-wide rollout, on-demand destination readiness, and migration/HA safety remain separate.

Residual risk: a pre-start hook checks a point-in-time snapshot; it does not fence concurrent external root changes or guarantee that a NAS remains available after startup. Do not describe this milestone as full failover protection.
