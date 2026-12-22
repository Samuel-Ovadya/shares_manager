# Read-only node API — first implementation (2026-12-21)

> **Release status (2026-12-22):** This document describes an earlier design or implementation slice. For the current private HTTP architecture, automatic registration, standalone WebApp writes, deletion and experimental cluster boundaries, see [architecture](architecture.md) and the [deployment guide](../deploy/README.md). Historical TLS and standalone-only restrictions below are not the current WebApp deployment contract.

Code commit: [3548a3a3](https://github.com/Samuel-Ovadya/shares_manager/commit/3548a3a316cb99de44ebdb4469c8c345865e1969). Merged by PR #10 (df94b3ae). Based on main `6fb100c9`. Standalone loopback pilot passed on 2026-12-21; production deployment and multi-node validation remain pending. Existing watcher service, queue worker, CLI, guest and cluster write behavior are unchanged.

## Runtime boundary

```mermaid
flowchart LR
    B[Web backend] -->|mTLS GET| A[Unprivileged Uvicorn h11 ASGI]
    A -->|Fixed token and EOF| S[Unix socket systemd activation]
    S --> R[Root one-shot read broker]
    R --> W[Existing watcher.observe or deployment]
    W --> C[Local CLI and catalog]
```

No root HTTP listener, SSH, recurring polling, beacon, cache, mutation endpoint or pmxcfs writes in this API. The existing periodic watcher is still separate; do not stop it until live validation and explicit migration. Operation worker is independent.

- node_api.py: ASGI service, explicit management bind address/port, TLS required, certificate-required security, no proxy headers/WebSocket/access logging, bounded request concurrency, one outstanding broker request; busy returns 429, no queued observations.
- node_api_protocol.py: private fixed tokens node/base/extended, response cap 16 MiB, overall local request deadline 80s.
- node_api_broker.py: systemd socket-activated root one-shot; SO_PEERCRED matches the dedicated pveshare-api UID, exact literal tokens only; no arguments, execution strings, credential exposure or write operations. Calls existing watcher.deployment or watcher.observe (VM probes false). Read token deadline 2s; systemd RuntimeMaxSec=75 and cgroup termination bound ordinary processes, not a guarantee against uninterruptible kernel tasks. Socket MaxConnections=1.
- systemd units: pveshare-api.service (unprivileged network process, strict filesystem sandbox) and pveshare-api-broker.socket / pveshare-api-broker@.service (local only). Do not apply mount namespace isolation to the privileged observer, which must see the real host mount tables.

## HTTP v1

All routes require the backend client certificate at TLS handshake. GET only. No request bodies; responses are JSON with no-store. On failure, only bounded typed error codes are returned. No anonymous health endpoint.

| Route | Semantics |
|---|---|
| GET /api/v1/health | Liveness and configured node identity, no PVE probe; not verified membership/readiness |
| GET /api/v1/node | Fresh verified local deployment and membership, eligible roster when verified, version fields |
| GET /api/v1/cluster | Same node/deployment evidence, including quorum when known |
| GET /api/v1/status | Fresh watcher observation with base probes only |
| GET /api/v1/status?extended=true | Fresh observation with connectivity probe; identical alias /api/v1/status/extended |
 
Status preserves the existing watcher schema, observed timestamp, catalog fingerprints, desired vs actual evidence and advisory findings. No synthesized remote mount state. Configured node mismatch or unexpected probe scope is rejected (503). Unknown/partial remains unknown/partial. Known routes reject other queries; unsupported methods 405, invalid parameters 400, unknown routes 404, busy 429, unavailable 503, deadline 504. TLS failures occur before HTTP. Backend must verify server SAN/expected authorized node and compare returned identity; do not use self-reported JSON or membership alone to trust a remote node. Backend fanout, visible-tab refresh, demand freshness aggregation and write endpoints are later work.

## Dependency and deployment prerequisite

Use the signed, maintained distribution packages for Uvicorn and h11, not a network-facing stdlib http.server or an arbitrary pip install. ASGI app is intentionally dependency-light (no FastAPI/Flask, no database); broker uses only existing Python modules and stdlib. Development tested Python 3.12.16, Uvicorn 0.52.1, h11 0.16.0, click 8.4.2. Actual target apt versions and transitive package security status must be confirmed before deployment. Check the [Debian Uvicorn tracker](https://security-tracker.debian.org/tracker/source-package/python-uvicorn), [h11 advisory](https://security-tracker.debian.org/tracker/CVE-2025-43859), [Debian package dependencies](https://packages.debian.org/trixie/python3-uvicorn) and current host metadata. h11 0.16.0 fixes the cited upstream request-smuggling issue; a distribution backport may also fix it. No claim of comprehensive dependency auditing or production security certification. The aiohttp distro package was not selected because the Debian tracker showed unresolved advisories during design review. Do not bypass package controls if a suitable maintained package is unavailable.

```sh
# On PVE only, review output before installing any dependency:
apt-cache policy python3-uvicorn python3-h11
apt-get -s install --no-install-recommends python3-uvicorn
```

### Planned manual installation (not executed)

Use a reviewed checkout of this exact code commit plus matching baseline watcher modules. Confirm existing /opt/pveshare-watcher is root-owned and trusted (no non-root write permission). Never replace existing CLI, watcher service, queue worker, or files on the NAS during the API pilot. Install only missing API files and units after reviewing conflicts.

1. Create dedicated non-login system user/group pveshare-api (never root; no other groups). Root-owned install tree /opt/pveshare-watcher with readable Python files, no non-root write. Install node_api.py, node_api_protocol.py, node_api_broker.py (0644 is sufficient); existing watcher.py, config_manager.py, attachment_manager.py and credential_guard.py must match tested baseline. Install the three units under /etc/systemd/system. No sudo rules.
2. Provision two distinct trust domains: server CA signs each node's server certificate with its exact management DNS/IP SAN; backend-only client CA issues *only* the WebApp clientAuth certificate(s). CA private keys stay offline and never copied to the node. Do not trust a general-purpose CA for incoming client auth, do not sign node/server or ordinary user certs with backend-client CA. Revocation/rotation: replace trust material and restart API explicitly, reissue client cert on compromise; this version does not have CRL/OCSP or individual peer fingerprint enforcement. This is a deliberately scoped CA authorization boundary.
3. Place node.crt, node.key, backend-client-ca.crt in /etc/pveshare-api/tls; directory root:pveshare-api 0750, key root:pveshare-api 0640, certs read-only to API. Backend keeps its client key and server CA, not the client CA signing key.
4. Root-owned /etc/pveshare-api/api.conf must explicitly specify PVESHARE_API_BIND=<management IP>, PVESHARE_API_NODE=<exact PVE node name>, PVESHARE_API_PORT=9443 (no wildcard bind). Limit firewall to WebApp backend source(s) before listener starts; never expose to WAN. Health reflects configured node; node/status verify live node identity.
5. Install dependency only after review; reload systemd and verify unit syntax. Start API for pilot (not enable at boot yet). API requires local socket; no guest service dependence. On rollback stop API and socket only, leaving CLI, periodic watcher, worker and mounts unchanged.

### Runnable live acceptance (standalone pilot passed)

Run the pinned [live-node-api.sh](../v2/live-node-api.sh) on standalone PVE as interactive root. It is a **disposable loopback pilot**, not a production deployment: checks installed baseline SHA-256 and distro package availability, recognizes either the exact earlier standalone watcher or the current watcher hash, downloads and verifies ten implementation/observer files from code commit 3548a3a3, stages all imports in /opt/pveshare-api-pilot rather than modifying the installed watcher, provisions throwaway separate TLS CAs and dedicated user, starts only the new API/socket, tests 35 seconds idle and health with zero broker activations, denies untrusted TLS and local UID, exercises actual socket-activated node/base/extended observation, compares mount IDs, native guest configurations, pmxcfs manager files and existing watcher/worker invocation identities, and cleans pilot files/credentials/account on exit. Retains root-only evidence, never stops existing watcher/worker. Refuses an existing API installation/staging directory, non-standalone mode, unknown installed watcher checksum, incompatible remaining baseline or queued/running operations. The only pilot-specific unit edit is the module directory; snapshots use the same pinned observer as the broker. Existing watcher file and service are preserved. Requires at least one existing matching mount and no concurrent administration. Review dependencies separately; no apt installation is automated. Live concurrency and injected failure tests remain additional coverage.

Script SHA-256: `3cb8d8c52b62b5c85e67c0f5d10f0fd1c64887580210ef9b0bcb093d5e5f1623`. Bash syntax check and disposable OpenSSL CA generation passed in development; first live run reached baseline checks and stopped safely because the deployed watcher was an earlier known revision (b1edae4a). The revised staging pilot passed on the standalone node on 2026-12-21.

Manual acceptance checklist (including further cases):

- Inspect unit/user and certificate permissions, dependency versions and firewall; API process non-root; broker activated only after an accepted local request, never a network listener.
- With API idle for >35s, confirm no broker invocations; existing periodic watcher is still running separately, so this is not yet a whole-host zero-poll claim. Health also does not start broker.
- Connect with trusted backend certificate and server CA using exact SAN (no insecure flags). Verify health, node/cluster, base and explicit extended responses against local watcher/CLI, matching observed timestamps and fingerprints; do not enable VM probes. Without client cert, with unrelated client CA, and with wrong server hostname/CA, TLS must fail.
- Verify unexpected methods, paths, query parameters and overlapping requests denied. Verify unreachable/timeout/partial observation handling without modifying existing mounts or guests. Record read-only pmxcfs/guest configuration/mount evidence before and after.
- Check broker socket path/permissions and direct access denial from an unrelated local user. Confirm no shell/mutation, no pmxcfs status publication, no new guest start ordering, no SSH.
- Only after successful standalone validation and user approval design migration off legacy periodic service. Actual multi-node/TLS deployment, distribution package compatibility, systemd socket activation integration and browser-driven backend refresh remain unvalidated.

## Validation performed

```sh
cd v2
python3 -B -m unittest -v test_node_api test_watcher test_status_aggregator test_watcher_service test_config_manager test_attachment_manager
systemd-analyze verify systemd/pveshare-api.service systemd/pveshare-api-broker.socket systemd/pveshare-api-broker@.service
```

168 isolated tests passed (15 new, 153 existing). Actual loopback Uvicorn mTLS tested valid client, no client, foreign client CA, wrong server CA. On-demand API routes, idle health, method/query rejection, concurrency, deadline/size limits, broker fixed commands and peer UID checked. Workspace forbids creating named Unix sockets, so client stream tests use mocks and broker tests use a real socketpair; actual named socket/systemd activation was subsequently confirmed by the standalone live pilot. Unit static verifier exit 0. Original local Python modules/tests were matched against GitHub baseline blob hashes. No deployment, guest changes or actual Proxmox test were performed during isolated testing. Subsequent administrator-reported live result below. No cluster test performed.

## Standalone live validation — 2026-12-21 (PASS)

Administrator-provided terminal output on standalone PVE, script commit [96c7a03](https://github.com/Samuel-Ovadya/shares_manager/commit/96c7a03db34114e17eb48b7f52f3f09eefe2a1f9). Target distro Uvicorn 0.32.0-3 (runtime 0.32.0) and h11 0.14.0-1.1 (runtime 0.14.0; Debian backport fixes CVE-2025-43859). All pinned code/module/unit checksums passed; earlier installed watcher retained.

- Actual systemd API ran under the unprivileged account; socket permissions correct.
- 35 seconds idle plus health requests resulted in zero API broker activations. Legacy periodic watcher remained running independently.
- Missing/foreign client certificate, wrong server CA/SAN, and unrelated local UID denied without observation.
- Mutation, VM probe and unknown routes denied without observation.
- Real socket-activated membership, base and extended CLI observations passed and matched direct observation evidence.
- Existing watcher file, mount IDs, guest configs, pmxcfs files, services and direct observations unchanged.
- Disposable API stopped and removed; existing services untouched.

Evidence retained on the host; not independently inspected. Static systemd verification printed an unrelated pre-existing dnsmasq service configuration warning; the pilot continued successfully. User explicitly prohibits touching dnsmasq; no change, restart or remediation performed or authorized. This is standalone loopback acceptance, not production exposure, certificate lifecycle, real multi-node, backend integration or live fault/concurrency validation. Existing periodic observer remains active; migrate only after explicit design/approval.
