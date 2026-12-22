# Development status and handoff

## Current release — 2026-12-22

**Scope:** standalone WebApp + node services, as exercised on a real single-node Proxmox installation. The release includes the experimental clustered path but is not a validated multi-node deployment. This record supersedes the earlier milestone tables and planned-work notes below; they are retained as history.

| Feature | Evidence / status |
|---|---|
| Alpine LXC bootstrap and private HTTP enrollment | Live standalone installation completed after installer fixes and recovery. 64 MiB / 2 GiB CT used; not a sizing benchmark or proof of uninterrupted clean install at final revision. |
| WebApp observed inventory, exact browser origins, writes and node enrollment | Live standalone; direct HTTP and reverse-proxy origin checks exercised. No built-in login or PKI. |
| Desired catalog publication and queue/worker | Live standalone smoke passed, including native pmxcfs publication/read-back, revisioned definition and preview. |
| Real SMB/guest lifecycle | Administrator-reported passing LXC and VM disposable lifecycle smoke: register, mount, startup policy, attachment register/attach/startup/detach/remove, unmount and local registration removal. Guest start and VM in-guest mounts were not exercised by those smoke scripts. |
| WebApp credential prompt, live controls, guest selection and automatic registrations | Implemented and exercised in the standalone WebApp; credential replacement and cross-node replication are not independently certified. |
| Attachment removal and share deletion | Administrator confirmed both workflows worked after fixes [7c8dbfc](https://github.com/Samuel-Ovadya/shares_manager/commit/7c8dbfc) and [8126466](https://github.com/Samuel-Ovadya/shares_manager/commit/8126466); detached metadata removal does not stop the guest. Runtime unknown remains distinct from configured state. |
| Native cluster catalog/queue writes, node checklist, owner-change mount requests | Implemented behind explicit experimental cluster install/effect gates. Mocked membership/owner/quorum tests pass; real multi-node replication, migration, HA and failover remain untested. |

### Final local regression checks

At the tested code revision [8126466](https://github.com/Samuel-Ovadya/shares_manager/commit/8126466):

- `python3 -m unittest discover -s v2 -p 'test_*.py'` — 267 passed.
- `node --test webapp/*.test.mjs` — 21 passed.
- `python3 deploy/test-install.py` — 7 passed.
- Bash/JavaScript syntax checks and all 53 deployment manifest entries passed in the local release source workspace.

These checks do not replace real Proxmox effects. The live reports above are operator evidence from the standalone development host, not a reproduced final clean-install run or cluster certification.

### Next work

- Use the [deployment guide](../deploy/README.md) for new installs and for explicit test commands. Existing validated installations should retain their catalog, queue, credentials and CT; no cleanup or reinstall is required to switch the checkout to main.
- Repeat the live smoke on a genuinely clean standalone host at the final release revision when available; inspect reboot/startup behavior separately.
- Validate quorum, native lock contention and replication, node enrollment/provisioning, guest ownership transitions, migration and HA on a disposable multi-node cluster before relying on those features. No guest-start or migration veto is authorized.
- Continue development from main via feature branches; record new evidence separately from this historical validation.


## Historical milestone baseline — 2026-12-20 to 2026-12-21

The following tables and resume checklist describe the earlier baseline only, not outstanding work for the current standalone release.

**Branch update (2026-12-21):** feature/status-transport contains read-only node API code commit [3548a3a3](https://github.com/Samuel-Ovadya/shares_manager/commit/3548a3a316cb99de44ebdb4469c8c345865e1969), standalone live pilot passed and merged by PR #10 (df94b3ae). Runnable [live-node-api.sh](../v2/live-node-api.sh) is delivered with this slice; first live run stopped at the earlier installed watcher checksum. Revised isolated pilot passed all checks on 2026-12-21, preserving installed manager; see [runtime notes](node-api-runtime.md). The following main milestone baseline remains historical.

**Code baseline:** [1c206567](https://github.com/Samuel-Ovadya/shares_manager/commit/1c2065678334e358f62b1e66be9104dd4e0be3ea) on main (merged PR #9). This documentation update is design-only. No new executable, systemd unit, configuration, live probe or deployment performed here. Start a new implementation branch from the updated main, not an older retained branch. [Commit history index](commit-history.md) records the repository's development history. [Architecture](architecture.md) and [node API design](node-api-design.md) are the authoritative target.

**Next slice (2026-12-21):** Native WebApp LXC bootstrap on `feature/webapp-lxc`, code commit [`d8a1e4a2`](https://github.com/Samuel-Ovadya/shares_manager/commit/d8a1e4a2bafd8918cb06e515f046ce1a0612d84f) — adds native container bootstrap, embedded live checks and runtime documentation; see [runtime design and live instructions](webapp-lxc.md). Installer and built-in verification implemented; local shell syntax/help/non-root checks passed; standalone acceptance passed. No existing guest, DNSMasq, watcher, worker, queue or host package changes performed by development. No permanent application deployment yet.

**Backend client slice:** [client transport](../webapp/node-client.mjs), [isolated tests](../webapp/node-client.test.mjs), [live pilot](../webapp/live-cross-ct.sh) and [instructions](../webapp/README-client-pilot.md) integrated. Standalone acceptance passed; permanent node API deployment and multi-node validation remain pending. Browser authentication is out of application scope; the operator handles access at the reverse proxy. No write endpoints or periodic observer migration included.

## Feature tracker

Legend: **Merged** = in baseline main; **Live standalone** = prior administrator-reported real PVE validation, limited to stated cases; **Isolated** = previously reported local automated checks, not multi-node evidence; **Planned** = not implemented. Not a new test run and not a blanket production certification.

| Feature / modules | Implementation | Previous validation / limits | Key commits / PR |
|---|---|---|---|
| Host share CLI registration, mounts, startup, removal; rollback/local locks | Merged | Live standalone disposable share lifecycle; preserve existing shares | 71f1d467, 815a0906, PR #1–3 |
| LXC bind mounts and VM VirtIO-FS native config, independent attachment lifecycle | Merged | Live standalone LXC runtime and diskless VM configuration; guest-side VM mount not implied | 815a0906, 1f339962, PR #2–3 |
| Actual JSON CLI inventory, guest runtime opt-in, ownership and exact mount identity | Merged | Live standalone, optional VM agent evidence; unknown runtime remains unknown | 4e66da9d, 173360f2, PR #2 |
| Cluster CLI foundation: stable IDs, ownership guards, scoped locks | Merged | 80 isolated checks and standalone live explicit share/attachment lifecycle, independent mount, held lock; no actual multi-node | 22ec383e, 7d31a492, PR #4 |
| Global share schema/catalog/import/CAS writer (config_manager.py) | Merged | Read-only + standalone publication/read-back; cluster writes rejected | 92566de0, 1a48f78c, PR #5 |
| One-shot observer/drift comparison (watcher.py) | Merged | Standalone live; read-only, no repairs | 2cf8f717, PR #5 |
| Periodic local watcher + atomic snapshot (watcher_service.py, systemd unit) | Merged; legacy target to replace | Standalone initial and repeated 10/30s polls; restart/failure recovery still pending | 32f722a4, 061d6440, 4f636955 |
| Operation request/state publication, CAS, expiry, claims, preview, independent background queue worker | Merged | Standalone live validation of preview and worker; no distributed lock | 7eba5249, 6233c89a, 038ea427, 6b0005fd, PR #5 |
| Startup policy preflight and approved reconcile-apply (startup_guard.py, startup_apply.py) | Merged | Standalone live no-op and both correction directions; no mount stop/start for startup-only | 10ec2d35, 94f3dbb2, 9040a9d3 |
| Node-local credential adoption/provision/update (credential_guard.py), access-denied classification | Merged | Isolated credential tests; share action live provisioning exercised; dedicated adoption/replacement and NAS failure classification not established by retrieved docs | 7b3c0186, 04725769 |
| Explicit share register/mount/unmount/remove and dependency-safe teardown | Merged | Live standalone share actions (disposable resources); not general multi-node automation | a03f4a32, d3c01b4b, 52e7d765 |
| Desired attachment definitions and owner-derived dependency (attachment_manager.py) | Merged | Isolated schema/CAS/owner moves/teardown checks; actual clustered ownership changes unvalidated | d8f06d66, 311739b4 |
| Explicit queued attachment register/attach/detach/remove for stopped local guests | Merged | Live standalone VM/LXC lifecycle reported in PR #5; no running hotplug/VM runtime guarantee | a993cd37, 4ad933db |
| Attachment startup-only enable/disable and read-only boot verifier | Merged | Live standalone diskless stopped VM, unchanged VM config/mount and verifier ran once; no actual reboot/start | 2cd10d41, 441da564, de1057a1 |
| Non-blocking guest startup and migration policy | Merged design | PR #6 documentation only. No startup hook installed; no blocking dependency authorized | beb8118f, c6c2f949 |
| Cluster membership/node discovery (watcher.py) | Merged read-only | 133 isolated tests and two standalone live polls; real cluster pending | b64878d5, 4188a26f, 4d834724 |
| Advisory owner-dependent share readiness (watcher.py) | Merged read-only | 140 isolated tests + standalone live; never guest-start/migration veto | a7b4483b, da74b65e, 9dbbee41 |
| Local and pure multi-node-shaped aggregation (status_aggregator.py) | Merged read-only | 153 isolated tests + daemon/fresh standalone live, remote inputs only isolated fixtures; fresh base does not invent extended observations | 787bfbbf, 232be706, 1c206567 |
| HTTPS node API / authenticated remote status collection | Merged via PR #10 | 15 isolated new tests incl. loopback mTLS; actual named socket/systemd and standalone loopback live pilot passed | 3548a3a3 |
| Demand-driven status service / remove periodic polls after validation | Planned | Requires idle, visibility, failure and migration tests; do not stop legacy service on production yet | [node API design](node-api-design.md) |
| HA LXC web frontend/backend | Planned | Base WebUI delivery pending; no application login/session store; reverse-proxy access control | [architecture](architecture.md) |
| Restricted catalog/queue broker and remote credential provisioning | Planned | No network write interface; local root tools only | [operation queue](operation-queue.md), [credential provisioning](credential-provisioning.md) |
| Distributed writer coordination, multi-node operation execution, installer, migration/native HA validation | Planned | Cluster writes fail closed; no live cluster evidence, no blocking guest policy | [cluster integration](cluster-integration.md) |

## Merged milestones (purpose, changes, evidence)

| PR | Merge commit | Delivered |
|---|---|---|
| [#1](https://github.com/Samuel-Ovadya/shares_manager/pull/1) | [71f1d467](https://github.com/Samuel-Ovadya/shares_manager/commit/71f1d467) | Lifecycle hardening: safe overwrite rollback, symlink skip, local locking, path conflicts, retryable VM detach. Source review at merge. |
| [#2](https://github.com/Samuel-Ovadya/shares_manager/pull/2) | [815a0906](https://github.com/Samuel-Ovadya/shares_manager/commit/815a0906) | Observed CLI status, LXC/VM checks, mapping identity, parsing/rollback, regression harness; 46 isolated checks initially. |
| [#3](https://github.com/Samuel-Ovadya/shares_manager/pull/3) | [1f339962](https://github.com/Samuel-Ovadya/shares_manager/commit/1f339962) | Documentation and live validation baseline (60 isolated checks, host/LXC, VM config and share suites). |
| [#4](https://github.com/Samuel-Ovadya/shares_manager/pull/4) | [7d31a492](https://github.com/Samuel-Ovadya/shares_manager/commit/7d31a492) | Cluster-compatible CLI primitives, stable IDs, local-only mutations, locks; 80 isolated and standalone live. |
| [#5](https://github.com/Samuel-Ovadya/shares_manager/pull/5) | [de1057a1](https://github.com/Samuel-Ovadya/shares_manager/commit/de1057a1) | Global catalogs, local credentials, watcher, queue, guarded share/attachment actions, startup-only operations. Targeted and standalone live; full regression suite not rerun at merge. |
| [#6](https://github.com/Samuel-Ovadya/shares_manager/pull/6) | [c6c2f949](https://github.com/Samuel-Ovadya/shares_manager/commit/c6c2f949) | Correct previous blocking guest-start proposal; advisory-only readiness, documentation only. |
| [#7](https://github.com/Samuel-Ovadya/shares_manager/pull/7) | [4d834724](https://github.com/Samuel-Ovadya/shares_manager/commit/4d834724) | Verified read-only node discovery; 133 isolated, two standalone polls. |
| [#8](https://github.com/Samuel-Ovadya/shares_manager/pull/8) | [9dbbee41](https://github.com/Samuel-Ovadya/shares_manager/commit/9dbbee41) | Owner-dependent share readiness, no enforcement; 140 isolated plus standalone live. |
| [#9](https://github.com/Samuel-Ovadya/shares_manager/pull/9) | [1c206567](https://github.com/Samuel-Ovadya/shares_manager/commit/1c206567) | Trusted aggregation and local fresh/snapshot collection; 153 isolated and standalone live. |

| [#10](https://github.com/Samuel-Ovadya/shares_manager/pull/10) | [df94b3ae](https://github.com/Samuel-Ovadya/shares_manager/commit/df94b3ae1d7793be81de1aa7c2dadc97f22879ea) | Read-only node API with TLS, root-socket broker and standalone live validation; no runtime deployment, migration or cluster writes. |

## Branch inventory (at code baseline)

All branches below were compared directly against baseline main on 2026-12-20. No unmerged ahead commits were reported. Retained refs not deleted by this update.

| Branch | Ahead / behind main | Last integrated commit / meaning |
|---|---:|---|
| feature/cluster-cli | 0 / 132 | e779d81b; merged PR #4 |
| feature/global-config | 0 / 24 | 441da564; merged PR #5 |
| feature/guest-startup-guard | 0 / 18 | 54b86143; merged PR #6, non-blocking correction |
| feature/cluster-node-discovery | 0 / 12 | 4188a26f; merged PR #7 |
| feature/share-dependency-readiness | 0 / 6 | da74b65e; merged PR #8 |
| feature/status-aggregation | 0 / 1 | 232be706; merged PR #9 |
| feature/status-transport | 0 / 0 | 1c206567; empty feature baseline, no SSH code |
 
## Resume here — next agent checklist

1. Read architecture.md, node-api-design.md and this tracker first. Verify actual current main head and branch changes since baseline (do not repeat all historical audit work).
2. Read the feature/status-transport branch runtime notes and code commit. Inspect only relevant changed files, verify current branch head, and prepare the standalone live API pilot. Standalone live validation passed and PR #10 merged; next backend authenticated client and demand-based aggregation.
3. The read-only slice is implemented; 168 isolated tests passed, including 15 new. The supplied pinned live-node-api.sh passed actual systemd Unix socket, disposable host TLS provisioning, no API-triggered idle probes, fresh evidence and no pmxcfs writes or guest changes. Preserve this result; no need to repeat for documentation-only merges. Production management-network deployment and backend demand-driven aggregation remain pending. Every future implementation slice must deliver its runnable live-validation procedure alongside the code; do not defer preparing it to another turn. No SSH. Do not alter queue/cluster write guards. See node-api-runtime.md.
4. The native WebApp bootstrap and bounded authenticated read-only client are implemented and standalone-validated. Next deliver the minimal read-only WebApp without built-in browser authentication. Reverse-proxy ingress is operator-managed. Persistent node API deployment and provisioning are separate, deferred work. Only migrate periodic observation after explicit deployment approval and end-to-end demand validation, preserving CLI and independent worker. Then test real multi-node read-only behavior; design broker/distributed writes separately. UI/backend later uses the same API. Do not block guest startup/migration at any stage.
5. After each feature, update this tracker with commit(s), files, purpose, exact tests run/results, remaining limitations and next step. Update commit-history.md or link the new PR/commit; do not mark planned work as implemented. Do not repeat full regression suites solely for documentation; choose relevant validation and explicitly state what was not rerun.

Prior validation sources are linked in the module-specific design docs and [CLI validation](../v2/CLI-validation.md). Reported historical test counts refer to distinct snapshots/suites and must not be summed.
