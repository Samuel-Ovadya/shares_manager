# Operation queue — proposed v1 design

**2026-12-20 target update:** durable queue and independent worker remain; status is pulled on demand over restricted HTTPS, not SSH, not via queue or periodic pmxcfs snapshots. Later narrow broker publishes writes; initial API is read-only. Clustered writes stay disabled. See [architecture](architecture.md), [node API design](node-api-design.md), and [tracker](development-status.md) for implemented share/attachment actions and validation.

Status: standalone preview and background worker passed live validation. Startup-only reconcile-apply passed isolated and standalone live no-op and both enable/disable correction tests. Earlier phase descriptions below are historical. The read-only watcher remains independent.

## Current boundaries

The root-operated CLI manages local share registration, mounts and guest attachments. The global config manager provides validated desired definitions, with root-only standalone CAS publication; distributed writes are blocked. The watcher compares the catalog with actual CLI observations and publishes transient local state; it never mutates infrastructure. The UI LXC must not be granted root SSH, raw shell execution, unrestricted Proxmox tokens or direct write access to pmxcfs. Manual per-node reconciliation is an explicit queued operation, not periodic drift correction.

## Storage and communication

Proposed canonical pmxcfs subtree /etc/pve/share-manager/operations/ with an immutable request per operation ID and a separate bounded state/result record. Organize by validated target node and operation ID (no arbitrary path supplied by the client). Use separate schema versions from share configuration. Only explicit submissions and state transitions write pmxcfs; polling, inventory and progress telemetry stay local in /run. No database or broker is required for this small deployment. Define retention and bounded queue limits (proposed 256 pending operations per node, 64 KiB per request/result, 7 days terminal history; tune after quota review). Do not remove live/uncertain records solely on age; operator-controlled cleanup must preserve recovery/idempotency history for its documented retention window. Never store credentials, raw arbitrary argv, command logs or guest-agent data in requests/results.

Mode detection uses verified local pmxcfs identity. Initial writer/consumer supports standalone only via the existing strict standalone guard and a dedicated cooperating local queue lock. All clustered enqueue/claim/update/cleanup operations fail closed until a native distributed synchronization/quorum strategy is validated, including split-brain, fencing and failover. Do not treat per-node flock or file creation as cluster-wide locking. Root-only local CLI is the first trusted submission interface; web access later requires authenticated mapped operator identity, authorization, CSRF protection, request validation/audit, and a narrowly scoped host broker. The web LXC never writes the queue directly.

## Request and result contracts (proposed)

Request fields: schema_version, operation_id (32 lowercase hex), operation_type (enumerated), target_node (exact validated node), scope (node or one share ID, later attachment ID), expected catalog fingerprint for node scope or expected share revision plus identity for share scope, requested_at, expires_at, actor (authenticated principal or explicit local root context), and approval reference/plan digest when execution is authorized. For first read-only preview type, no execution approval is needed. Proposed maximum queue lifetime 5 minutes; reject unreasonably future timestamps and stale requests. Retries reuse the same operation ID only for identical request content; same ID with different content is conflict. No arbitrary user parameters, filesystem paths or raw secrets. The execution plan is server-generated from live state and validated catalog, not submitted CLI commands.

State: operation_id, request_digest, target_node, status, monotonically increasing state revision, timestamps, worker claim identity (node and process/boot instance), bounded result codes/findings, and verified postcondition evidence references. The original request is immutable. State revision CAS with read-back under queue lock prevents cooperating writers from overwriting one another. Record claims before any side effect. An incomplete or malformed request/state is quarantined from execution and surfaced as an error rather than regenerated blindly. If request publication succeeded but initial state publication failed, phase 1 refuses automatic recreation, including on duplicate submission. Report incomplete/uncertain and require explicit operator review. A future recovery workflow needs separate design and evidence.

States: queued -> running -> succeeded | partial | blocked | failed | uncertain. Queued requests can expire or be cancelled before claim. Preview may produce a successful plan even with blocked findings (explicit per-action status). Cancellation is not an interrupt of an active unsafe mutation; running work must finish safely or become uncertain. A process/node restart with an abandoned claim is uncertain; never automatically reassign to a different node or rerun side-effecting operations. Recover via fresh observed state and explicit reviewed operator action. Distinguish no-op, action succeeded, failed, blocked, and uncertain from job completion; no-op only when live evidence confirms desired condition already holds.

## Worker execution and reconciliation

Independent lightweight queue consumer (or separately scheduled service) polls every 2 seconds initially, only its own target node. It must not block the observer on a long operation. Serialize local infrastructure operations; existing CLI locks cover only some operations, so complete CLI/queue lock ordering and migration/ownership coordination must be designed and tested before mutating executor is enabled. Keep queue locks short-lived: claim with durable read-back, release lock, execute at most one authorized step under appropriate infrastructure/guest locks, reacquire queue lock to record result. Never hold the queue lock across a long mount or systemctl operation. Check quorum/deployment, fresh config revisions, verified identity/ownership, authorization, expiry and credentials at claim and immediately before effect. Changes to target/plan invalidate execution; do not opportunistically repair new drift. If expiry passes mid-job, stop safely before next action and report partial/uncertain, not rollback blindly. Postcondition checks use fresh CLI inventory, not the exit code or watcher snapshot alone.

Node reconciliation workflow:
1. Operator selects a node (or one share on it) and requests reconcile-preview.
2. Worker reads fresh catalog and CLI status, compares desired/actual, constructs bounded proposed actions and blocked reasons. Each action identifies resource, exact desired revision, relevant observed preconditions, expected effect and potential disruption. Unknown state never generates a destructive action. Report credentials unverified, manual/on-demand idle state is valid.
3. UI presents the plan (or CLI prints JSON). Confirmation binds actor, scope, plan digest, revision/catalog and expiration to a new reconcile-apply operation. A preview is not a reservation. If state changes, re-preview. Do not use plan approval to authorize unrelated mutations.
4. Target worker verifies all preconditions, checks current ownership for local attachment actions, runs only supported fixed CLI verbs with validated arguments, verifies actual outcomes, records per-action result and refreshes status through the normal observer.
5. No implicit registration without verified provisioned credentials. No auto-unmount, detach, delete, overwrite, assignment change, global attachment rewrite or guest restart. Current disable command may stop/unmount; safe startup-only policy repair requires a separate supported operation before enabling that reconciliation case. A selected destination has to be explicitly assigned; node reconciliation never overrides selection or interferes with migrations. No automatic reconciliation-triggered queue submissions by the watcher.

Explicit administrative mount/unmount/attach/detach/enable/disable/register operations can later use the same typed transport with their own authorization, safety contracts and pre/postcondition verification; not an arbitrary CLI proxy.

## Staged implementation and acceptance

1. Strict schema and state transition model; bounded standalone root-only enqueue/list/get and compare-and-swap queue records, no worker/mount changes. Tests include invalid/unknown fields/types, path traversal, secret rejection, duplicate ID, stale revisions, concurrent writer, wrong target, cluster refusal, expiry, malformed/partial publication and permissions.
2. Standalone read-only queue consumer for reconcile-preview only; no infrastructure mutations, safe claim, persisted results, expiry/restart uncertainty, no other-node execution, independent polling, live test on node-a. Fresh observation and per-resource evidence, plan digest, no new registration or change to guest.
3. Define safe executable action subset and infrastructure locking, verified credentials and approved-plan authorization before introducing reconcile-apply. Exercise disposable resources with explicit operator approval; verify mount/service/guest preservation.
4. Implement authenticated web broker and minimal Alpine LXC UI; prove distributed locking/quorum and validate real multi-node operation independently before enabling clustered writes/claims. Migration/startup/HA guards are separate work, not guarantees of the queue.

Node-wide manual reconciliation remains the goal, with optional per-share scope. No automatic drift remediation, extra database, persistent network listener or unrestricted shell is required.

## Implemented phase 1 contract

The root-only operation_queue.py tool supports prepare, enqueue, list, get, cancel and expire in verified standalone mode. All queue commands, including reads, currently refuse clustered/ambiguous mode. Prepare outputs a candidate request with generated ID, local node and actor local-root; it writes no pmxcfs metadata. Node scope binds the catalog fingerprint; optional --share binds the share revision and full-definition digest. Only reconcile-preview is accepted, and it cannot run yet. TTL is 1–300 seconds, canonical UTC timestamps, no future request accepted. The caller persists the exact request for idempotent enqueue. An identical existing request returns the committed record even if it has since expired/cancelled; different content under the same ID is rejected.

Queue records live in /etc/pve/share-manager/operations/<node>/<operation-id>.request.json and .state.json. Request/state are individually published by same-directory temp + rename + readback, not one transaction. The separate local queue lock serializes all cooperating commands. Directory entries are checked for symlinks/unsafe ownership; partial pairs and invalid records are surfaced and block new submissions, with no automatic recovery. Read-only list does not create queue metadata. A new submission checks target and desired revision/fingerprint before writing and immediately before each publication; future execution must independently revalidate. Phase 1 implements only queued revision 1 -> cancelled or expired revision 2 (explicit expected state revision). Past-expiry queued records are flagged expired_pending; no automatic expiration until a future worker. Cancel only before expiry, expire only after expiry. No worker claim, running state, repair plan or mutation executor is exposed. Limits are 256 queued records and 512 total records per node, plus bounded individual JSON files. Retention and cleanup are deferred; do not delete records manually or rely on a quota exemption.

Run on the standalone PVE node as root, with checked config_manager.py and watcher.py in the same trusted directory:

```bash
umask 077
set -o pipefail
python3 -B operation_queue.py prepare |
  python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["ok"]; print(json.dumps(d["request"]))' > /root/preview-request.json
python3 -B operation_queue.py enqueue /root/preview-request.json
python3 -B operation_queue.py list
# Use exact ID returned by enqueue, while request remains valid:
python3 -B operation_queue.py cancel OPERATION_ID --expected-revision 1
python3 -B operation_queue.py get OPERATION_ID
```

32 isolated queue tests passed (validation, no-op mode guard, duplicate submissions, identity/digest binding, stale revision, partial publication, limits, expiry, lock and symlink checks). No live pmxcfs test for the queue yet. No changes to existing CLI, config manager, watcher or service, no additional runtime.

## Live queue foundation validation

Administrator output on December 20, 2026 confirmed prepare, publication/read-back, duplicate submission retaining original queued revision 1, one listed operation with no errors, cancellation with expected revision 1 and final cancelled revision 2. No existing infrastructure operation was invoked by these metadata commands. Actual multi-node validation remains deferred.

## Implemented phase 2: standalone preview worker

Upgrade operation_queue.py together with queue_worker.py before generating worker results. Existing phase 1 request and queued/cancelled/expired state records remain readable unchanged. Running and worker-terminal state records add claim and result fields; older phase 1 code cannot read these, so use the updated queue CLI. States: queued revision 1 -> running revision 2 -> succeeded/blocked/failed/uncertain revision 3. Existing cancellation/expiry transitions from queued remain revision 2. The claim binds a unique worker ID, boot ID and claim time; terminal transitions require the exact claim. Only reconcile-preview is accepted. Cancel cannot interrupt running work. The state result is limited to a read-only candidate plan, typed finding and candidate-action codes, bound scope/desired revisions, observation time, full catalog fingerprint, warning count and digest. Candidate actions are not executable commands, approvals or proof of readiness. Mount or registration candidates always require further verification/provisioning; destructive and attachment repairs are blocked or review-only. Unknown observations produce inspection candidates only. A successful preview means plan generated, not reconciliation applied.

The worker holds a separate local singleton lock across observation and takes the short queue lock only for metadata claims and final state publication. A new worker holding the singleton lock marks any prior running records uncertain, never replays. Expired queued requests transition to expired without a probe. Incomplete queue records block consumption until reviewed. It checks request identity, expected catalog/revision and expiry before observing, then checks stable full catalog before and after observation and immediately before success publication. A raced/failed final publication may leave running until a later worker reports uncertain. No mutation commands, no credential access, no network listener, no pmxcfs status polling writes (only operation state transitions). It invokes the existing read-only watcher with connectivity enabled, VM probes opt-in. Its own standalone lock does not serialize monitoring; monitoring and previews may perform concurrent read-only observations. A preview is not an infrastructure lock or authorization to execute.

First live pilot: root on the verified standalone node, using all checked modules together in /opt/pveshare-watcher:

```bash
# Prepare and submit a new preview through operation_queue.py as above.
python3 -B queue_worker.py once
python3 -B operation_queue.py get OPERATION_ID
```

The once command processes at most one oldest eligible local request, or reports none. It also expires past-deadline queued requests and marks abandoned claims uncertain. Optional run mode loops with a two-second delay after each cycle; no systemd worker unit installed yet. If queue is busy or coordination fails, worker exits nonzero rather than proceeding; service restart/backoff policy requires next live validation. Plan output is bounded to 128 resources and max document size; oversize is blocked, not truncated. A successful preview does not allow apply yet.

25 isolated worker/plan tests plus 32 queue, 17 service, 36 watcher, 61 configuration and 80 CLI regression checks passed. Actual worker claims/result publication on pmxcfs still need the live test. No automatic repair, credentials, web authorization, queue retention, distributed synchronization or migration execution yet.

### Live preview validation and background service

Administrator-provided output on December 20, 2026 confirmed targeted submission, durable claim, revision 3 succeeded with preview-generated, zero probe warnings, consistent host share, unknown runtime inspection candidates for the two VMs (agent probe opt-out), identical persisted result digest on read-back, and no duplicate execution on a second once invocation. Claim-to-result approximately 244 ms. This is standalone read-only preview validation, not apply or cluster validation.

The queue worker now retries only known transient local queue-lock contention for up to three seconds at 100 ms intervals; no retry of a failed operation body. Other errors exit fail-closed. v2/systemd/pveshare-queue-worker.service runs the read-only worker independently of pveshare-watcher, with two-second delay between cycles, five-second systemd restart delay and bounded start attempts (5 per 60s). It does not start the Proxmox cluster service, install dependencies or enable VM probes. A failed process after claim leaves running until the next worker marks it uncertain. If the unit hits its start limit, inspect queue state and errors before manually resetting failure/restarting. No periodic pmxcfs writes when no state changes. Live background worker deployment remains unverified; existing queue CLI and preview results are unchanged.

28 isolated worker tests (three new lock-retry tests); all previous regression suites pass; systemd-analyze verify passed locally. The proposed next mutation milestone is [authorized reconciliation executor](reconcile-executor.md), not yet implemented.

## Implemented phase 3: startup-only apply

See [authorized executor](reconcile-executor.md). The only new request type is reconcile-apply, restricted to one local share with a successful unexpired preview and exact guarded preflight. `prepare-apply PREVIEW_ID --share SHARE_ID` returns a request and approval_digest; `enqueue FILE --approve-digest DIGEST` requires the exact digest of the request. Existing preview request/state records remain readable. Install startup_guard.py and startup_apply.py alongside the updated queue and worker together; old queue readers cannot interpret apply records. The worker holds the global-config, registration and attachment locks during checks/effect/verification and briefly reacquires the queue lock for approval revalidation. No queue lock across systemctl. A verified apply may finish after expiry because the effect was authorized before expiry; never hide the verified outcome. Abandonment or failed postcondition is uncertain, never replayed. Root-only standalone, no browser authorization or multi-node writes yet.

## Live startup-policy apply validation — December 20, 2026

Administrator-provided output confirms a consistent share no-op (`startup-already-consistent`, changed=false, claim to result ~351 ms). A separate disposable share was registered and mounted independently of any guest. Changing its desired policy to on-demand triggered an explicitly approved startup disable; publishing revision 2 with always policy triggered a separate explicitly approved startup enable. Both operations reached durable revision 3 succeeded (`startup-policy-reconciled`, changed=true), claim-to-result approximately 1.14 s and 1.13 s respectively. In both cases the test compared the original mount ID and systemd invocation ID and verified that both were unchanged, with the service remaining active. The final read-only guard confirmed matching mount, desired/actual enabled and unchanged unit hash. No automatic drift repair, mount/guest reconciliation, credential provisioning or clustered writes have been validated by this test.
