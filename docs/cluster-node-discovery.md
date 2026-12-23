# Read-only cluster node discovery — initial slice

## Design
The observer reads verified pmxcfs membership (/etc/pve/.members) and the existing guest owner roster (/etc/pve/.vmlist). The local CLI remains the sole source of mount, guest device, runtime and service observations. Membership is not remote runtime readiness.

With Corosync configuration present, validate the local member, bounded node roster, unique IDs, declared count, online flags and quorum. Retain offline configured members in the assignment roster (when quorate); never assume that they are ready. Without quorum, eligible nodes are unknown. Malformed cluster evidence yields clustered-or-ambiguous, never standalone. Existing standalone verification remains unchanged.

The observer checks normalized membership and existing desired catalogs, guest owner roster and registration evidence before and after inventory collection. A change invalidates that poll. The additive membership snapshot contains quorum and per-node online evidence, not addresses or secrets. Local credential metadata may be inspected on a verified assigned node; this is not authentication proof.

Existing share assignments remain unchanged: selected nodes and all eligible nodes are explicit distribution policies; per-node mount policy remains independent of guest use. Desired attachments follow the observed owner; dependency outside selection remains a finding, not authorization to expand assignment or mount. A future slice will explicitly report owner-dependent placement and forced mount/readiness reasons, including persistent-device dependencies. Remote status requires a fresh snapshot from the relevant node. No cluster writes, operations, preparation, auto-repair, service changes, guest-start or migration vetoes. Native migration readiness remains not-validated.

Reference: Proxmox VE administration guide, pmxcfs special status files (https://pve.proxmox.com/pve-docs/pve-admin-guide.pdf).

## Validation
133 isolated tests passed: test_watcher, test_watcher_service, test_config_manager and test_attachment_manager. Includes offline membership, invalid evidence, no quorum, ambiguous mode, standalone mode, and local cluster-mode observation. Actual cluster data and live PVE behavior remain unvalidated; do not deploy to a cluster as production-ready.

Next: validate on real PVE (standalone regression plus real cluster fixture), then enrich owner-dependent and forced-placement readiness without mutating assignments. Clustered writer and queue coordination remain separate design work.

Standalone live validation (administrator output, 2026-12-20): pinned checksums passed; two read-only polls on node-a succeeded with membership null, stable catalog fingerprint, complete inventory, zero warnings, matching active share, and unchanged attached/detached VM observations. Guest runtime was unknown because VM probes were not requested; credential provisioning remained unverified. No actual cluster was tested.
