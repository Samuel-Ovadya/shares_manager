# Automatic watcher enrollment and final validation plan

## Installer contract

The fresh node installer will ask for an optional internal WebApp URL. Leave it empty for manual configuration. Install the node API first, confirm its health, then call:

    python3 -B /opt/pveshare-api/register_watcher.py \
      --webapp-url http://10.10.30.3:8080 --node-api-ip 192.168.20.21

The helper derives the node identity from local pmxcfs, binds the request to the node API management IPv4, and sends only the schema version and node name. A failed enrollment does not undo node services or change the local watcher. Repeat the same command safely after fixing connectivity. No daemon, heartbeat, certificate, credentials, DNS or SSH changes. The final installer must stage this helper and its already-required observer/config dependencies.

## WebApp configuration

Optional auto-enrollment in root-controlled /etc/pveshare-web/nodes.json:

    {
      "transport": "http",
      "nodes": [],
      "registration": {
        "enabled": true,
        "allowed_cidrs": ["192.168.20.0/24"]
      },
      "enable_writes": false
    }

Use the actual trusted node management range, or individual /32 entries. This example is not a confirmed firewall configuration. For a seeded deployment, retain the existing nodes and anchor. For an empty list, the first verified registration becomes the anchor and is retained across restarts. The existing collector treats cluster membership as authoritative for current nodes; adding an unrelated standalone host does not make it part of the original roster.

Node -> WebApp: direct private origin, not Traefik. WebApp -> node: TCP 9080, the node private API. Restrict both directions using the existing firewall. Traefik remains the browser ingress. The WebApp never accepts forwarded IPs, browser-origin enrollment, hostnames, callback URLs or caller-supplied destination ports. The callback verifies the fixed node health endpoint and claimed name, then atomically saves the registry to /var/lib/pveshare-web/registered-nodes.json. Enrollment is serialized; conflicts do not overwrite an existing identity or endpoint. An administrator can inspect the registry and stop the WebApp before deliberately changing an address/identity. The existing eight-node bound applies. The same live registry feeds the reader and opt-in write gateway. Enrollment is off by default and is trusted-network admission, **not cryptographic authentication**; only trusted management hosts may enter the allowed range.

## Remaining order (no live UI tests until the write work is ready)

1. Cluster-wide desired catalog writes: verified pmxcfs and quorum, native PVE domain lock, fresh roster/expected-revision/CAS checks, one global definition under /etc/pve/share-manager/shares. Assign and change per-node policy while preserving immutable identity; offline assignments are not proof of readiness. No local mount action occurs during catalog publication.
2. Cluster queue writes/claims: scope request/results to the target node under the existing /etc/pve/share-manager/operations layout (use the canonical operation_queue.DIRECTORY constant), verify target membership and quorum, coordinate writers/claim transitions using a tested cluster lock. Keep the independent local worker and guarded CLI; never execute remote-node commands from another node. Attachment lifecycle remains explicitly scoped to the current guest owner. Do not hold a distributed lock while doing network mounts, guest runtime work or systemctl.
3. Run isolated contract/integration tests. On the standalone node verify exact live pmxcfs paths, revision conflicts, queue transitions, and actual local actions. Do not create a one-node cluster, fake quorum, or label this a real multi-node test. Real cross-node replication, locking under contention, quorum loss and migration remain unverified until a real cluster is available.
4. Run one end-to-end WebUI test after those writes are ready. Test enrollment, definitions, policy, live observations and intentional queued actions. Use a disposable share/guest only for destructive lifecycle validation.
5. Inventory the existing project install before removal: current config/catalog/queue/credentials and mount usage, systemd units and drop-ins, code paths, temporary evidence and specifically identified project test CTs/VMs. Preserve backups and user data; distinguish a registered production share or attached guest from a disposable test object. Preview the cleanup plan and obtain explicit confirmation before deletion; never wildcard-delete guests, mounts, NAS data or unrelated units. Stop project services in dependency order, remove approved project artifacts, then verify no residual listener, socket, unit, mount or approved test guest remains.
6. Fresh end-to-end installation from one pinned reviewed version: CLI, node API/watcher, worker, WebApp LXC, optional enrollment, then read/write smoke tests. No login inside the WebApp, no CA/PKI, no DNSMasq modification, no guest startup or migration veto.

Current status: isolated enrollment implementation and cluster catalog foundation (verified roster, quorum guard, same publication path and revision checks). The native distributed lock adapter and cluster preview queue are implemented behind explicit opt-in gates; cluster mutation execution remains disabled. See cluster-write-progress.md. Nothing has been installed on any Proxmox host. The development branch includes a fresh standalone installer, manifest, cleanup and live smoke scripts under deploy/. Do not deploy it with the old read-only bundle.
