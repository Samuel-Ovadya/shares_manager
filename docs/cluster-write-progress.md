# Cluster write architecture and validation

The WebApp uses direct private HTTP to each enrolled node; authentication and TLS at the browser ingress are the operator's Traefik responsibility. Node API access is restricted to the WebApp's configured source IPv4. Watchers observe live CLI evidence on demand and discover new eligible registrations through the idle worker; they do not repair mount/device drift.

## Native transaction boundary

The fixed root-only Perl adapter uses PVE::Cluster::cfs_lock_domain with the domain pveshare-catalog-queue. Acquisition and subprocess duration are bounded. The Python child checks verified quorum/roster, target, deadline, revision and canonical paths before publication. Shared share and attachment catalog writes take this lock. Attachment publication checks current guest owner, assigned share, revision, conflicts with desired definitions and a fingerprint of the legacy attachment records captured around a read-only observation. The observation stays outside the native lock.

Queue requests, claims, completion and catalog publications use the same native lock. An effect claim reserves the catalog and serializes effects across all node queues. Running or uncertain effects block new claims and metadata publication. The worker holds only local infrastructure locks during host effects; native lock transactions revalidate the claim, request expiry, desired revisions, assignment and current owner immediately before execution. Attachment deletion publishes inside a short native transaction. Mount, unmount, systemctl and guest commands never execute under the native lock. The existing stopped-guest, device identity, path, dependency and credential checks remain in use. No automatic retry, guest startup veto or migration hook is installed.

## Deployment and recovery

The default install remains standalone. `deploy/install.sh --clustered` explicitly enables the experimental cluster path on a clean first node; `--clustered-node` installs only the local services on additional nodes, retaining the existing shared catalog. All participating nodes must run the same release. The host broker uses PVESHARE_CLUSTER_CATALOG=1 and PVESHARE_CLUSTER_EFFECTS=1; the worker uses cluster_preview_worker.py run --effects. WebApp config enables enable_cluster_catalog and enable_cluster_effects. The separate gates allow metadata-only rollout. Credentials are node-local. The explicitly approved WebApp credential dialog may submit to a selected node only with cluster effects enabled; the private HTTP link is plaintext and must be restricted to trusted systems. Alternatively use credential_guard.py provision SHARE_ID --clustered locally. The new cluster provisioning path still needs live multi-node validation.

An abandoned effect becomes uncertain, not queued. To release its reservation, inspect actual mount, service, device and catalog state on its original target node. Stop that node's queue worker and run:

    python3 -B /opt/pveshare-api/cluster_transaction.py --review-effect OPERATION_ID

The command requires an interactive explicit review confirmation and the local worker singleton lock; it records a reviewed terminal state with the original claim and outcome code, without retry, repair or marking success. Start the worker again only after inspection. A lost/unavailable node must be recovered or reviewed through a separately designed administrative procedure; the reservation is deliberately not released remotely.

## Validation limits

Local tests exercise real temporary catalog and queue storage, synthetic membership/quorum changes, stale revision, owner changes, cross-node claims, review, abandoned claims and the worker's dispatch/approval boundary. They do not execute PVE host effects or the actual Perl lock. The standalone smoke script exercises the real native lock and writes a disposable definition into the same pmxcfs path, plus the HTTP write/preview path. The lifecycle smoke script exercises real host/guest effects on a specifically tagged disposable stopped guest and a disposable SMB share.

Cluster mode is not yet live validated. Validate native locking, replication, quorum loss, migration and multi-node effects on a disposable cluster before relying on it. Native queue reservations serialize cooperating Share Manager writers only; they are not PVE guest migration locks and cannot fence direct CLI or external administrators. Do not overlap manual PVE guest starts, migrations, storage edits or legacy CLI changes with queued operations. The standalone cleanup script refuses clustered deletion; first-node and additional-node installation modes do not support an in-place upgrade of legacy deployments.


Selected-node creation and additions support a single revision-checked list; removal needs node-local decommission and an explicit native-lock transaction targeting the removed node. Shared attachment ownership and local registration/credential/mount absence are checked before publishing. A multi-removal UI edit applies removals one at a time and reports partial completion. No cluster-wide credential store or automatic teardown is introduced.


## Standalone release status — 2026-12-22

The standalone smoke and both disposable LXC/VM lifecycle runs passed on the operator's host, as did WebApp attachment and share deletion. See [development status](development-status.md). These results do not validate multi-node cluster operations. Selected-node deletion is supported only after decommissioning/deassigning all but the final assigned node, then verifying local decommission and no dependencies before native-lock deletion. All-eligible cluster share deletion is not enabled.
