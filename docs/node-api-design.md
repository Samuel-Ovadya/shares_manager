# Node micro API — approved pull-based architecture

> **Release status (2026-12-22):** This document describes an earlier design or implementation slice. For the current private HTTP architecture, automatic registration, standalone WebApp writes, deletion and experimental cluster boundaries, see [architecture](architecture.md) and the [deployment guide](../deploy/README.md). Historical TLS and standalone-only restrictions below are not the current WebApp deployment contract.

Status: design approved 2026-12-20; first read-only API implemented on feature/status-transport 2026-12-21, standalone loopback live validation passed 2026-12-21; merged by PR #10; production deployment pending. See [runtime and test notes](node-api-runtime.md). Main includes the validated API milestone after PR #10. Baseline: main at 1c2065678334e358f62b1e66be9104dd4e0be3ea (PR #9). This supersedes the previous suggestion of periodic polling as the target and any SSH transport proposal.

## Transport decision — private HTTP mode

The base WebApp deployment may use an explicitly configured plain HTTP node endpoint on the private management network, restricted by a fixed TCP source IPv4 address and operator-managed firewall. No reverse proxy headers are trusted by the node service. This is network-based access control, not cryptographic authentication: inventory is unencrypted, and trusted peers can read it. The existing mTLS implementation remains available but is not required by the private HTTP deployment. The fixed read-only broker, demand-driven behavior, no-SSH rule and all existing guest/worker safeguards remain unchanged. Browser ingress remains operator-managed. Write endpoints are outside this decision and require separate design and approval. No public listener, certificate provisioning, or automatic firewall changes. The private HTTP installer is staged for standalone live acceptance; do not treat development tests as live validation.

## Current implementation and transition

- watcher.py: one-shot read-only observation and comparison (CLI source).
- watcher_service.py: continuous serial base 10s / extended 30s polling, root-only atomic /run/pveshare-watcher/status.json. No beacon, network listener or pmxcfs snapshot writes. It remains implemented/deployed until explicitly migrated.
- status_aggregator.py: pure trusted node-keyed snapshot aggregation; CLI reads only the local snapshot or --fresh takes a fresh local base observation. No remote transport. Existing freshness depends on snapshot interval; adapt to explicit request/cache age and errors without fabricating a periodic schedule.
- queue_worker.py: checks queue every 2s independently; fresh probes required for explicit operations, not continuous inventory. Standalone mutation guard remains.
- feature/status-transport was identical to main at the baseline. No SSH implementation to retain or remove was found in that branch comparison.

## Node API v1 (proposed contract)

All requests backend-to-host, authenticated HTTPS. Prefer mutual TLS with a dedicated management trust domain and per-node identities; first implementation selects unprivileged Uvicorn/h11 with separate backend-only client CA, server CA and socket-activated fixed root broker; see runtime notes for rotation and residual constraints. Restrict listener to management interfaces/network, do not expose to browser or public internet. Backend validates peer identity against an authorized node/endpoint mapping, not a self-reported JSON node or arbitrary user-supplied URL. Discovery uses verified PVE membership as roster evidence; membership alone does not authorize a node or prove API health. No SSH (including SSH command wrappers), unrestricted PVE token, shell strings or raw argv.

| Method / route (proposed) | Behavior |
|---|---|
| GET /api/v1/health | Minimal authenticated API liveness, no CLI invocation or mount claim |
| GET /api/v1/node | Verified local identity, deployment/roster evidence and supported schema/version; no secrets |
| GET /api/v1/status | Fresh base observation using existing validated local watcher |
| GET /api/v1/status/shares | Share view of base observation; do not duplicate probing if same in-flight request |
| GET /api/v1/status/attachments | Attachment view; owner-local evidence only |
| GET /api/v1/status/extended | Explicit connectivity probe; VM probes separate explicit authorization/opt-in, default off |

Implemented first slice: health, node/cluster, base and explicit extended connectivity; no VM probe or write endpoints. filtered views may be derived by backend rather than separate endpoints if that reduces code. Do not add write endpoints to the initial slice. The read API has no catalog/queue/guest/service mutation, credential exposure or automatic reconciliation. Use versioned bounded JSON; include authenticated local node, mode, actual observed_at and request receipt time at backend, catalog/attachment fingerprints, membership, resource findings, warnings and probe errors. Return typed errors (401/403 auth, 429 busy, 503 unavailable, 504 deadline as appropriate), not raw CLI stderr. Unknown/partial data is not absence. Reject mismatched source identity/schema, cross-node evidence, unsafe/oversized payload, stale/mismatched revisions. GET operations may be coalesced while in flight; never return cached values as fresh. Preserve timestamps. Base and extended evidence age separately.

## Refresh lifecycle and failure behavior

- Initial visible dashboard fetches relevant eligible nodes in bounded parallelism; manual refresh makes a fresh request.
- While visible, refresh at a configurable, measured cadence (not an always-on node timer). Hidden/inactive clients pause; resume with fresh fetch. Backend stops recurring work when no active demand; coalesce multiple sessions. No periodic backend heartbeat/status or node beacon when no active session. An already-started bounded probe may finish after closure.
- Health check is not share readiness. An unreachable node remains in roster and is shown unavailable; last known values may be retained transiently with age and stale label. Backend restart may lose cache; show unknown, not fabricated healthy data.
- Set finite connection/overall request deadlines, cap response/concurrency, single-flight local status and bounded outstanding work. Do not let a slow NAS/guest probe stall the entire dashboard or block operation worker. Use existing fixed local CLI invocation, output cap and process cleanup; do not claim kernel I/O can always be interrupted.
- No high-frequency status writes to pmxcfs; optional root-local last-result cache for compatibility only; no persistent monitoring database. No continuous extended or VM guest-agent polling by default.
- Operation completion triggers affected-node refresh only with active UI; verification in worker is independent of UI and not optional.

## Future write boundary (separate milestone)

Browser ingress authentication/access control is operator-managed at the reverse proxy; the base WebApp contains no login/session/user database. Future write authorization and request integrity are a separate design gate. The backend-to-node authenticated transport is a separate boundary and is unchanged; certificate issuance/PKI automation is not part of the base WebApp. A narrowly scoped authenticated host broker exposes only typed catalog read/update, approved operation preparation/submission and bounded result retrieval; host validates expected revisions, authorization, scope, operation ID, target, expiry, approval digest and mode. No generic exec endpoint, absolute path, client-supplied shell commands, or web LXC direct pmxcfs write. Privileged calls run through fixed known local functions under a reviewed least-privilege boundary; do not simply expose an unrestricted root HTTP service. Credential updates are separate explicit encrypted authorized operations using local credential_guard and private stdin; never log/store passwords in queue, pmxcfs, browser storage or status. Node-to-node mutation coordination, distributed locking/quorum/fencing and migration races must be designed and tested before cluster writes. Do not change the current standalone guard as part of read API.

## Implementation sequence and acceptance

1. Review existing CLI observer/aggregation and service units against this contract, choose minimal maintained HTTP/TLS implementation and privilege boundary. Implement read-only API using existing observation functions, isolated mocked fixtures, identity/authorization, timeout, malformed/oversized responses and zero-mutation tests. No SSH.
2. Adapt backend-side trusted aggregation to demand-based freshness, bounded fanout and independent extended/guest fields. First live standalone API test passed the idle/health/authentication/actual observation/workload preservation checks; live fault/concurrency cases remain pending. Acceptance scope: health no probe, single fresh status matching CLI, idle no probes/no pmxcfs writes, denial for untrusted peer, errors and timeouts; verify existing mounts and guest configuration unchanged.
3. Replace scheduled watcher service only after validating on-demand path and rollback, retaining one-shot CLI and operation worker; no stop/restart of share or guest services. Demonstrate idle WebUI closed = zero scheduled observations, visible refresh = only demand-driven probes. Keep prior unit documented as legacy, uninstall/disable only with explicit deployment approval.
4. When a real cluster is available, verify roster, authenticated peer binding, partial outage, owner change, per-node data, no writes and no SSH. Then design restricted write broker, distributed queue coordination/credential transport with separate acceptance. Build UI/backend against read contract and add writes only after safety gates are met.

Do not implement pre-start blocking, migration gating, auto-remount, daemon beacons, cluster status replication or SSH fallback. See [architecture](architecture.md) and [development status](development-status.md).
