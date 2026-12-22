# Watcher — read-only observation and decision logic

> **Release status (2026-12-22):** This document describes an earlier design or implementation slice. For the current private HTTP architecture, automatic registration, standalone WebApp writes, deletion and experimental cluster boundaries, see [architecture](architecture.md) and the [deployment guide](../deploy/README.md). Historical TLS and standalone-only restrictions below are not the current WebApp deployment contract.

**2026-12-20 target update:** [node API design](node-api-design.md) supersedes recurring status collection as the target: use demand-driven authenticated local API, no SSH/beacon/pmxcfs status replication. The periodic implementation and historical validation below are preserved until a verified migration. The standalone queue worker, credential guard, advisory dependency discovery and aggregation are now merged; see [tracker](development-status.md).

Status: initial one-shot observer passed standalone live validation. Periodic read-only service and atomic local snapshot passed initial standalone startup/publication; repeat polling, transport and operation execution remain pending.

## Responsibilities and trust boundaries

The watcher is a small Python 3 component on each Proxmox host, not inside the UI LXC. It reads the validated global share catalog from pmxcfs and actual local state through the installed v2 CLI. The CLI remains the only integration surface for host mounts, guest config and runtime. Shared attachment records are already included in CLI status; do not maintain a second attachment database. The future web LXC consumes bounded authenticated status through a restricted host interface, not direct privileged filesystem access, SSH shell, or an unrestricted Proxmox API token.

Initial implementation: a one-shot observer and pure comparison function, then a single local systemd service/timer or long-lived process after benchmarking. No new dependencies, database, credentials, mount/unmount, service enable/disable, guest mutation, queue consumption or pmxcfs writes. Keep privileged execution confined to the host and fixed read-only CLI argv; no shell expansion or user-supplied commands. VM agent execution remains explicit opt-in for trusted guests: the existing CLI's global --probe-vms flag probes all locally owned VM attachment guests, so leave it off until that scope is authorized. LXC probes already occur in CLI status.

## Inputs, observations and freshness

1. Verify deployment mode and local node identity. Standalone with valid mounted pmxcfs and no Corosync is a primary mode. Clustered mode is read-only; invalid/ambiguous deployment, membership or loss of quorum is a health/coordination condition, never interpreted as standalone or permission to mutate. Membership is not eligibility; use a verified eligible-node roster, not guessed hostnames. In the initial standalone case only the verified local node is eligible. A missing cluster roster makes eligibility unknown.
2. Read and validate catalog through config_manager read-only functions. A missing, malformed, conflicting or inaccessible catalog is unavailable, not empty. Record desired revisions and a deterministic catalog fingerprint; if it changes during a poll mark the comparison ambiguous and repeat later.
3. Run the installed CLI at its verified local absolute path: --json status for base observation; independently schedule --json status --check-connectivity, optionally --probe-vms only with explicit authorization. Suggested initial targets: base every 10 seconds and extended every 30 seconds, adjusted after measurement. Do not overlap polls; use monotonic deadlines, bounded output, timeout/child process cleanup and backoff. A probe timeout never blocks the queue in future. No claims of frequency when execution exceeds the interval.
4. Validate exit status, JSON envelope/schema, matching local node, timestamps, unique/valid identities and field types. A failed/partial poll is not proof of resource absence. Preserve last good values marked stale with their original timestamp and separately report the latest attempt/error. Mark fields independently unknown/not probed/stale; a basic poll must not erase a previous extended observation or refresh its timestamp. Only compare identity-dependent observations if the definition/identity still matches. Suggested staleness threshold: three expected intervals (configurable), with observation age and clock uncertainty exposed.
5. Compare desired share IDs against local registrations; for existing records compare exact share name, server and mount path (no inferred DNS alias equivalence; conservative mismatch for spelling differences until explicitly normalized). A match to a local CLI registration does not prove its credentials match credential_ref. Check per-resource fields independently; CLI warnings are currently unstructured strings, so do not infer a missing resource from a warning-bearing or incomplete inventory. Also confirm local registration directory accessibility before claiming a missing registration, because the CLI can return an empty shares list for a missing directory. The observer must not parse secret-bearing registration files. A warning on an unrelated VM does not invalidate positive host or VM observations.
6. Expose current actual state separately from desired policy and drift. Record per-check evidence and reasons, not a single Boolean. Unknown never becomes false. A matching mount identifies the observed CIFS mount; TCP/445 reachability is not an authentication or NAS I/O test. No credential file contents or arbitrary unbounded command output in status.

## Distribution and policy resolution

Distribution is explicit; selected-nodes is used for existing imported shares and supports the requested restriction. all-eligible-nodes remains an opt-in alternative; new-share defaults should be confirmed in UI design (the earlier cluster design suggested all eligible). Selected nodes are permitted destinations, not proof of provisioning or physical mount status. For an eligible node, selected inclusion or all-eligible distribution permits registration; node-specific mount_policy overrides default_mount_policy. An explicitly assigned node outside the verified eligible roster is not ready. A node can be selected and forced to mount without any CT/VM by choosing always (persistent/startup) or an authorized one-time mount (no policy change). Force mount never bypasses identity/conflict checks, assignment, or permissions. Manual drift handling means the periodic watcher never auto-remounts, unmounts, registers or modifies startup configuration.

| Desired/actual condition | Decision |
|---|---|
| Assigned, registration known absent | missing-registration; provisioning required; no automatic operation |
| Registration absent but inventory incomplete | unknown-registration; retry/inspect |
| Assigned, same ID but mismatched endpoint/path | identity-conflict; block any future mutation pending review |
| Assigned, mount identity conflict | mount-conflict; never unmount automatically |
| always + matching mount + service enabled | host policy matching (independent health/credential readiness checks still apply) |
| always + known absent mount or disabled service | mount/startup-policy drift; report independently |
| manual or on-demand + present matching mount | valid manual/prepared mount; not drift |
| manual or on-demand + absent mount | allowed in idle state; not drift; dependency readiness assessed independently |
| manual or on-demand + service enabled | startup-policy mismatch (proposed initial semantics: independent manual/start-demand mount, no unconditional boot mount) |
| service state unknown / mount unknown | corresponding check unknown; not drift by inference |
| local registered share not assigned here | unexpected-local-registration; report and retain, especially if guests use it |
| local registered share absent from valid catalog | unmanaged-local-share; report (including legacy IDs); never auto-adopt or delete |
| NAS reachability false / unavailable | health degraded / unknown; not evidence mount absent or permission to detach |

on-demand allows explicitly authorized dependency preparation; it does not turn polling into a reconciler or gate guest startup. Always policy is desired boot mounting, not proof boot ordering exists. There is no last-guest automatic unmount.

## Attachments and migration

Use the CLI's ownership, configured, mapping_matches, slot_conflict, attached and runtime independently. Only the current observed owner provides guest runtime; remote duplicate definitions are not failed attachments. Unknown owner is unresolved. Report recorded_attached as bookkeeping/intent, not observation; if it disagrees with observed config, expose the discrepancy rather than rewriting either. Detached registration with unknown runtime is not a missing mount fault. Guest runtime absent/conflict is meaningful only with a usable local observation; configured VM plus absent runtime need not indicate broken host configuration. Attachment startup flags are observed only until an explicit desired startup-policy contract exists. A configured/matching attachment with a missing global share, or an attached guest on an unassigned node, is a dependency inconsistency to report; never detach it or block guest start. Recheck owner before any future operation; periodic observation is not a lock.

Example migration: a VM/CT using a share selected for A and B may be prepared on B even if it has no other attachments. If B is not selected, report destination not authorized; operator must explicitly expand assignment or select another node. If selected but not prepared, report prerequisites missing; explicit per-node operations can provision credentials, register the share, prepare the mount and validate native path or VM mapping independently of migration. Manual policy requires a matching pre-existing mount. Do not infer migration completion from disappearance on A. Do not unmount A after migration. All-eligible distribution avoids manual assignment expansion but does not eliminate preparation or native migration restrictions. Multi-node VirtIO-FS mappings, native migration, HA and fencing behavior still require validation; no synchronous startup or migration gate is planned; no claim of failover readiness from this observer.

## Output and local persistence

Versioned local snapshot with node, watcher/CLI/schema version information (unknown if not verifiable), mode, poll timestamps, catalog fingerprint/revisions, per-field freshness, shares/attachments and health findings. Separate assignment, registration, credential provisioning (unknown until trusted provisioning evidence exists), mount state, startup state, runtime, reachability and dependency readiness. Mark final migration readiness unknown/not validated until native mapping and migration capabilities are validated. A snapshot may be written atomically under root-controlled /run/share-manager/ on the local host; no high-frequency writes to pmxcfs. Last snapshot after restart may be absent; UI must show unknown rather than synthesize state. Restrict access, report bounded sanitized errors, no secrets. An unreachable host can be marked stale/offline by the future aggregator using last received timestamps; the failed host cannot report its own loss.

## Deferred operation queue and security

Separate explicit authenticated operations from polling; a future executor on the target node validates operation ID/type, resource ID, current revision, assignment, ownership, authorization, expiry, credential readiness and lock state. Fixed argv allowlist, no shell or raw secrets; provisioning uses a separate protected channel. Queue claims require validated synchronization/quorum. Verify postconditions from fresh CLI results; ambiguous crashes remain uncertain pending inspection, not blind retries. A queued request or successful exit is not observed state. The periodic watcher never independently enqueues operations.

## Operator-triggered node reconciliation

Manual drift handling includes an authenticated **Reconcile node** action in the future web UI, independently available on each node. Optionally narrow it to one share on that node. Reconciliation applies desired configuration to that node's actual state; it does not silently adopt actual state into the global catalog, change other nodes, remove assignments or alter global attachment definitions. The observer remains read-only and never initiates a repair, even for always policy.

Flow: select node -> request a fresh read-only reconciliation preview -> display per-resource proposed actions, skipped/blocked checks and reasons -> operator confirms the plan -> backend enqueues a structured request with unique operation ID, exact target node, authorized resource scope, expected desired revisions/catalog fingerprint, approved plan identity, authorization context and expiry -> target-node executor claims it, revalidates the plan against fresh observations, desired revisions, ownership, local dependencies and locks -> executes only approved supported CLI operations -> verifies postconditions via new CLI inventory -> publishes bounded per-resource results and refreshes the node snapshot. The preview is not a reservation; unexpected changes invalidate affected actions rather than expanding the approved plan. The backend must enforce node/resource authorization; UI button visibility is not authorization.

| Detected inconsistency | Proposed node reconciliation action |
|---|---|
| Assigned registration missing, identity/path valid | Register with the intended global ID only after verified credentials and authorization; otherwise block as provisioning required |
| always policy, matching registration, mount absent | Mount if identity, authorized path and dependency checks succeed |
| always policy, startup disabled | Enable startup only using a validated operation; account for any CLI mount/start side effects in preview |
| manual/on-demand policy, matching mount present | Preserve the mount, no repair |
| manual/on-demand policy, startup enabled | Propose startup-only disable; current CLI disable stops the service and may unmount, so block until a safe startup-only operation is available or use a separately approved disruptive workflow |
| Wrong filesystem, unexpected/unmanaged registration, conflicting ID/path | Block; resolution requires explicit separate operator workflow, never automatically unmount/delete/overwrite |
| Missing credentials, unknown/partial/stale evidence, inaccessible node, ambiguous ownership | Block or skip with reason; no guessed repair |
| Attachment discrepancy | Report; only explicitly approved supported local-owner attachment repair after the desired attachment contract and dependency/guest ownership checks are implemented. Never detach or rewrite global intent as an implicit node repair |

A node-wide plan may contain several independent resource actions. Serialize overlapping local mutations using the future validated locking contract (including coordination with direct CLI operations). Preserve any working mounts, and stop on unsafe/uncertain conditions for affected resources; a partial result may include successful, skipped, blocked and failed items. Do not report the whole node as reconciled unless all intended postconditions were verified. A repeated request must be deduplicated and rechecked, not blindly replayed. Offline target requests expire rather than being silently redirected to another node or executed unexpectedly on return. Distinct nodes may be reconciled independently when shared configuration/guest ownership constraints and distributed locking permit. In standalone mode the same feature targets the sole local node.

Proposed job status: queued, running, succeeded, partial, blocked, failed, expired or uncertain. Each action has its own verified outcome, and the UI shows fresh observed state rather than inferring success from job status. No global reconcile-all button is required for the first implementation. No new daemon, database or secrets in the queue.

This is a future explicit queue operation, not part of the initial read-only watcher implementation. Acceptance coverage: one-node isolation, no mutation during preview/polling, stale revision/plan rejection, duplicate requests, blocked credentials/identity/ownership, no unintended unmount/guest changes, partial action results, offline expiry and observed verification. Cluster execution remains blocked until validated synchronization and quorum handling are available.

## Proposed implementation order and acceptance

- Pure comparison functions/validated input and output contract tested with captured sanitized fixtures, including local/remote ownership and the current detached VM warning.
- One-shot observer, read-only catalog and CLI integration with finite time/output budgets, partial failure, invalid/stale input and catalog-revision races.
- Local snapshot and scheduling with no overlapping polls, extended freshness and systemd least-privilege review.
- Standalone live read-only pilot: expected existing mounted share and owner VM, detached unknown VM, no writes to pmxcfs or runtime. Use approved disposable resources for external drift tests; do not disrupt existing workloads.
- Later: restricted status transport and aggregation; credentials/queue/distributed locking, operator-triggered node reconciliation and dependency/migration coordination as separate designs and tests.

Test cases must include valid always/manual/on-demand policies, missing and duplicate registrations, corrupted catalog, foreign identity/mount conflict, incomplete inventory, warnings unrelated to successful resources, remote/unknown ownership, unknown guest runtime, stale extended observations, unassigned nodes, migration destination eligibility, credential evidence unknown, and zero mutation calls. Live multi-node validation is deferred until a real cluster exists.

## Initial one-shot implementation

Run the checked files from the same trusted root-controlled directory (the observer imports config_manager.py). The installed CLI must be available at /usr/local/sbin/pveshare, resolving to the root-owned verified executable. No worker/service is installed.

```bash
# On the standalone PVE host as root:
python3 v2/watcher.py
python3 v2/watcher.py --check-connectivity
# Opt in only for trusted locally owned VM guests:
python3 v2/watcher.py --check-connectivity --probe-vms
```

Produces one JSON comparison on stdout: schema and watcher version, node, observed/generated timestamps, catalog fingerprint, probe-request flags, per-share desired/observed state, registration/assignment/policy, findings, and local/remote attachment observations. No CLI raw warning strings, credential references or passwords are forwarded. Warning count is retained; use the CLI for detailed troubleshooting. Unavailable catalog, invalid/old observation, unsupported deployment or racing catalog changes produce a structured nonzero failure, not an empty catalog. Membership with Corosync is conservatively labeled clustered-or-ambiguous and eligibility remains unknown; a verified cluster eligibility provider is future work. The one-shot observer does not cache last-good observations, calculate per-field stale history, publish a file, or schedule repeated probes. Those are the next slice. Missing registration evidence requires stable local config filename metadata plus complete warning-free inventory. This is a conservative check, not atomic locking. Local mounts/guest states remain time-of-observation evidence.

The CLI process runs with fixed read-only arguments, a 60-second deadline and a 2 MiB stdout limit. Cleanup terminates its process group; an uninterruptible kernel task or CLI-internal temporary files after forced termination are residual limitations. Do not treat this timeout as a guarantee that every kernel/remote action is bounded. No credentials, queue operations, mount changes or pmxcfs writes are performed by this observer.

```bash
python3 v2/test_watcher.py
python3 v2/test_config_manager.py
python3 v2/test_cli.py v2/pve_share_manager.sh
```

36 isolated watcher tests, 61 configuration tests and 80 CLI regression checks passed. No actual PVE watcher run yet; live validation remains required. No new dependency or service is installed.

## Standalone one-shot live validation

Administrator-provided output on December 20, 2026 confirmed verified standalone mode, matching global/local share identity, active enabled host mount, NAS reachability and matching local VM attachment runtime. A separate detached VM's unavailable guest-agent probe produced an unknown runtime finding; one warning correctly prevented negative registration evidence. Existing working resources showed no drift. Credential and migration readiness correctly remained unknown/not validated. No independent access to the node or multi-node validation is claimed.

## Periodic service and local snapshot (next slice)

The separate watcher_service.py process uses the existing one-shot observation function; it does not change the CLI or the global catalog. Install verified watcher.py, config_manager.py and watcher_service.py together under root-owned /opt/pveshare-watcher/ and install v2/systemd/pveshare-watcher.service into /etc/systemd/system/. The unit runs as root because the CLI requires root, with restrictive runtime directory permissions, umask and NoNewPrivileges. It deliberately avoids filesystem/mount namespace virtualization that could obscure the host's mount observations. It orders after pve-cluster.service if started, but does not start that service. No additional package, timer, database or network listener.

The service publishes /run/pveshare-watcher/status.json using same-directory atomic replacement with 0600 files and a 0700 systemd-managed directory. It takes an exclusive local observer lock (not a distributed lock) and uses one serial polling loop, with fixed delay after completion and bounded failure backoff. Normal polling defaults to 10 seconds, extended polling to 30 seconds; extended polls also supply normal observations. Extended connectivity runs by default. Recurring VM-agent inspection is disabled unless an operator explicitly adds --probe-vms to the service command; this probes all locally owned VM attachment guests. Optional --base-interval and --extended-interval are integer seconds (1–3600; extended not shorter than base). The CLI's own bounded read-only calls and cleanup still apply.

Read the runtime snapshot with:

```bash
python3 -B /opt/pveshare-watcher/watcher_service.py status | python3 -m json.tool
```

The versioned snapshot has independent base and extended streams with last attempt, finish, error and last successful observation. A failed poll retains the prior success without refreshing its observed timestamp. A normal poll cannot overwrite the extended stream. Read-time freshness is unknown, fresh, degraded after a newer failed poll, stale after three configured intervals, or clock-uncertain. Fresh means age, not healthy: check per-resource findings, warning count and nullable observations. The reader reports whether extended and base node/mode/catalog fingerprints match; consumers must additionally check resource identity and owner continuity before displaying extended information alongside newer base state. There is no automatic field merge or repair. A partial successful poll may replace a previous observation with unknown fields; historical per-field last-known-good caching remains a future refinement. No dashboard transport yet. Snapshots are transient local runtime state: a new service run starts unknown, and systemd may remove /run state on stop/reboot. Do not treat a retained snapshot or a systemd active state as proof of an online node; future aggregation needs authenticated receipt timestamps.

Validation: 17 isolated service/scheduler/snapshot tests, 36 watcher tests, 61 config tests, 80 CLI checks; systemd-analyze verify passed in the development environment. Live service start, actual polling/permissions, restart and workload preservation remain to validate on the standalone host. Cluster eligibility, authorization, queue, reconcile execution, dependency readiness and multi-node tests remain deferred.

### Initial periodic service live result

Administrator-provided output on December 20, 2026 showed the systemd unit loaded, enabled and active, one Python task, 10 MB current memory (19.6 MB peak), initial extended/base poll completed in approximately 237 ms, both streams freshly read about six seconds after startup, no observation errors/warnings, consistent catalog fingerprint, and no host-share drift. VM-agent probing was disabled as configured, so guest runtime remained unknown while native guest configuration was observed. This confirms service startup and first snapshot only, not later 10/30-second polls, restart or failure recovery on real PVE. The next design is the [operation queue](operation-queue.md).
\nLater administrator output showed base observations advancing from 13:26:32 to 13:27:03 UTC and extended observations from 13:26:12 to 13:26:42 UTC, with both freshness states remaining fresh. This validates repeated independent periodic polling on the standalone test node. Live restart and failure-recovery tests remain pending.\n