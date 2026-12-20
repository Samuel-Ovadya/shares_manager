# Guest startup and migration — non-blocking observation

**2026-12-20 handoff:** the read-only discovery, advisory readiness and aggregation milestones are merged. Next is the [on-demand node API](node-api-design.md); see [tracker](development-status.md). The non-blocking invariant below remains unchanged; historical next-step text is retained for context.

Status: approved direction corrected after PR #5. This supersedes the proposed blocking pre-start hook. No runtime hook was implemented or installed.

## Non-negotiable user decisions

- Share distribution: selected nodes, with current guest ownership as an additional dependency and explicit forced-mount placement independent of attachments.
- Drift handling: manual, independently per node.
- Credentials: provision/update through the manager on user request; NAS owns credential rotation.
- Operations: explicit queue requests addressed to the relevant node.
- **A missing, failed or conflicting NAS mount, attachment inconsistency or unavailable Share Manager component must never cause Share Manager to block a guest start.** Do not install a pre-start gate or make Proxmox guest startup depend on a successful Share Manager service. Proxmox retains control over its native guest operations; the manager cannot guarantee that Proxmox itself will start a guest with a broken device.

## Watcher and migration readiness

Use existing CLI field observations and global desired catalog. Observe guest owner from Proxmox at each poll, rather than storing a fixed owner in an attachment. Identify whether each attached share is required on the current owner, selected for independent placement, or explicitly forced to mount. A persistent attachment can require a share even with attachment startup disabled.

Report local registration, exact observed mount identity, mapping/device state, credential readiness, ownership, and stale/unknown information separately. If the guest moves to a node on which a share is not ready, report an actionable inconsistency there; never modify guest configuration, stop/start a guest, block migration, silently overwrite assignments, or repair unrelated drift as a side effect of observation. An explicit per-node reconciliation request can provision/update credentials, register or mount a share, or perform a separately approved attachment operation when its prerequisites are satisfied.

Existing configuration and watcher services run independently of guest startup. The prior optional attachment startup verifier orders work before autostart but is not required by Proxmox guest startup; its failure must not become a guest-start veto. Do not add new blocking dependencies or hookscript enrollment. Review whether the existing ordering introduces avoidable startup delays before any future modification, without changing the validated standalone release automatically.

Where an ordinary local directory is exposed because a mount is missing, the watcher must highlight the risk of guest writes to the wrong filesystem. This is a warning and manual reconciliation case, not authority to prevent the guest from starting. The manager cannot guarantee NAS availability after observation or that native Proxmox device constraints allow a guest to start.

## Next development step

Define cluster node discovery and owner-dependent share readiness while retaining standalone support. Start read-only: verified membership and ownership, effective assignment (selected, attachment-required, forced), and per-node readiness. Do not enable clustered writers or automatic remount/attach until explicitly designed and approved. Use targeted tests for new owner-change and dependency reporting behavior; a real cluster test remains pending until the user has a cluster.

No snippets storage, hookscript configuration, guest start veto, or new guest startup service is needed for this design.
