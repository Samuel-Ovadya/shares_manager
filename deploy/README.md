# Standalone deployment and WebApp operations

Run from a complete reviewed repository checkout; do not mix the earlier HTTP pilot bundle with this version.

Prerequisites: Proxmox root shell, writable standalone pmxcfs, distro-provided Python Uvicorn/h11, CIFS utilities, trusted node and CT networks. Review package security status; the installer offers to install missing CIFS/Python dependencies from the configured distro repositories with explicit consent. Existing firewall rules must permit only the WebApp CT to reach node TCP 9080 (paired HTTPS). Route browser HTTPS through Traefik to CT TCP 8080 and the separate HTTPS machine origin to TCP 8081. Fresh browser origins must use HTTPS; restrict direct CT HTTP to the trusted reverse proxy. Existing explicitly configured legacy HTTP origins expose passwords and cookies in plaintext. Fresh write-enabled WebApps require a password; no anonymous HTTP node enrollment is performed.

For a genuinely new installation, skip cleanup. Clone the repository, then run `bash deploy/install.sh` as root.

## What the deployment directory contains

- **Operational:** `install.sh` creates the WebApp and node services; `cleanup.sh` inventories/removes an inactive project install; `migrate-to-cluster.sh` converts a standalone install; `update-attachment-placement.sh` is the guarded updater for existing standalone installs; `update-web-origins.sh` changes the exact browser-origin allowlist.
- **Validation:** `smoke.sh` and `lifecycle-smoke.sh` run the HTTP, queue and disposable guest/NAS checks. Their client scripts support those flows. `test-install.py` and `test-migration.py` are isolated regression tests, not installers.
- **Shared support:** `unit-preflight.sh` is sourced by the installers; `SHA256SUMS` checks the pinned deployment payload. The previous one-off staging script and feature-update wrappers were development helpers and have been removed.

1. Only if replacing an old installation: run `bash deploy/cleanup.sh` for inventory on the old node; review the output. Decommission real registered shares and guest attachments through the CLI first if you intend to remove them. The cleanup refuses active mounts, registered shares, attachment records, pending or uncertain queue records, and cluster mode. `bash deploy/cleanup.sh --apply` requests confirmation and saves a root-only tar backup before removing the listed project paths. It leaves guest deletion, older pilot evidence and unknown paths to explicit administrator review.
2. Run `bash deploy/install.sh` from the reviewed checkout on the clean node. It can bootstrap a new Alpine CT (1 core, 256 MiB RAM, 2 GiB disk, zero swap by default) or use a verified empty bootstrap CT. Bootstrap uses at least 256 MiB for package installation; the selected RAM is restored before the service is deployed. Lower RAM options (64/128 MiB) remain available for constrained environments, but may cause reclaim and I/O stalls even without OOM kills. Select 512 MiB if monitoring indicates further headroom is needed. The default is a practical starting point, not a load benchmark. Enter management IPs, exact HTTPS browser origins, the HTTPS machine origin, permitted private node CIDRs (or explicitly flexible policy), and a 12–256 UTF-8-byte administrator password. The first node is the pinned anchor; its TLS certificate and token are generated before the API starts. The installer starts the on-demand API/socket brokers and queue worker, not the legacy periodic observer. It initializes empty shared catalogs and refuses preexisting project paths.
3. The installer does not send automatic smoke or enrollment requests. Verify services and sign in using the normal Traefik HTTPS browser origin; verify the pinned anchor appears in the WebUI. The older HTTP smoke and lifecycle scripts target the legacy deployment protocol and must not be used against this paired/password-protected install. Any live security or lifecycle tests require separate operator review.

Standalone is the default; cluster metadata, preview and effect execution require explicit experimental cluster mode. The revised secure fresh install has not been live-validated; multi-node/HA remains experimental. Installation failures leave identifiable resources for inspection; no automatic destructive rollback.

The manifest covers the deployment payload and scripts; obtain the checkout from a trusted pinned commit. The manifest is an integrity check, not a signature.

### Cluster installation (experimental, not live-validated)

Use `bash deploy/install.sh --clustered` on the first clean, quorate node; it creates the WebApp and shared catalog. For each additional clean host, run `bash deploy/install.sh --clustered-node` on that node. Enter the existing WebApp CT private address; no second CT or shared catalog is created. Create a one-time invitation in the existing WebUI and run `bash deploy/enroll-paired-node.sh HTTPS_MACHINE_ORIGIN` on the new node using the private pairing export printed by the installer. Ensure the WebApp node CIDR policy permits the new node's address. All nodes must use the same version. Provision SMB credentials per assigned node using the WebApp credential dialog with cluster effects enabled, or locally using `python3 -B /opt/pveshare-api/credential_guard.py provision SHARE_ID --clustered`. Cluster UI provisioning is not live-validated. Read [cluster-write-progress](../docs/cluster-write-progress.md) for operator review and limitations. Do not use standalone cleanup on a cluster.



### Convert standalone to the first node of a new cluster (experimental)

Use the two-phase in-place migration only when creating a **new Proxmox cluster on the original standalone node**, not joining an existing cluster. The installed runtime must match this checkout. Keep the original node name, effective management IP, WebApp CT and its IP. Take independent Proxmox guest/configuration backups too. Paired HTTPS with the existing administrator password gate is supported. Legacy anonymous HTTP remains a separate compatibility path; never downgrade a paired installation.

1. Before creating the cluster, restrict browser **and machine** ingress (including direct access and port 8081) for the entire maintenance window. Keep the host-to-CT test route available. Do not make concurrent guest, CLI, mount or catalog changes. Run:

   ```bash
   bash deploy/migrate-to-cluster.sh --prepare CTID
   ```

   Enter `PREPARE`. The script verifies the installed payload and original membership, refuses pending/uncertain work or pending automatic registrations, closes ingress and pauses the project services and their startup entries. The CT itself stays running. Existing NAS mounts, guest configurations and their startup units are untouched. A root-only backup is retained at `/root/pveshare-cluster-migration`. It contains local credentials; never publish or share it.

2. Create the new cluster on the original node using the normal Proxmox procedure. Do not add another node yet. Verify that the original node is the sole member and quorate. The script does not edit Corosync.

3. Run:

   ```bash
   bash deploy/migrate-to-cluster.sh --apply CTID
   ```

   Enter `MIGRATE`. The script verifies the same catalogs, queue and local configuration fingerprints and the native lock. It enables cluster broker and WebApp flags, switches the worker to the native cluster queue, validates the existing transport and cluster catalog, then starts the cluster worker. For paired HTTPS it checks effective trust and read-only inventory/catalog using the existing pinned node API while the WebApp is stopped, then verifies the live WebApp's readiness and enabled password gate without logging in or sending a password over HTTP. The legacy unauthenticated HTTP WebApp retains its original compatibility smoke. No new WebApp, credential replication, share recreation or data deletion. Reopen browser access only after successful validation.

4. Once additional clean nodes have joined the cluster, install their services with `bash deploy/install.sh --clustered-node`. The installer now generates and activates a paired identity before starting its API. Use the HTTPS WebUI invitation workflow and the printed private pairing export. Do not enable legacy registration or deploy a second WebApp. Existing selected-node shares stay assigned to the original node; explicitly add assignments and provision credentials on additional nodes.

To abort **before forming the cluster**, run `bash deploy/migrate-to-cluster.sh --cancel CTID` and enter `CANCEL`. It verifies unchanged original standalone state before re-enabling services. Backups are retained; before another prepare, review and move the previous backup directory out of the fixed path.

If apply fails before worker activation and recorded state remains unchanged, it restores the old configuration but keeps services paused on clustered PVE. Inspect the error and retry apply. Failure or interruption after worker activation requires manual inspection of the recorded phase, services and queue. Never blindly restore the old configuration or replay operations. No automated cluster downgrade, data restore or cleanup.

Run `python3 deploy/test-migration.py` for isolated orchestration and failure-path tests. Real Proxmox cluster conversion, multi-node behavior and HA remain unvalidated; test on a disposable original node first.

### Existing validated installations

The final main branch contains the same runtime payload as the last tested development revision. To move an existing clean checkout to main, fetch and switch branches; do not reinstall or remove the WebApp CT, credentials or catalog. Use the guarded attachment placement updater only if the installed code needs updating. Always quiesce operations first.

### Recover from DHCP or repository connectivity delay

The WebApp bootstrap waits for IPv4, a default route and repository DNS before installing packages and after resizing/restarting the CT. It times out after 24 bounded attempts; it never edits host DNS or silently ignores unavailable repositories.
If creation succeeded but package bootstrap failed before application identity/directories were created, retry only that tagged CT:

```bash
bash webapp/install-webapp-lxc.sh --resume CTID 256
bash deploy/install.sh
```

Choose **n** when asked to create a new CT, then enter the resumed CTID. If runtime bootstrap already completed, use the existing-CT path directly.


### Manage allowed browser origins

Specify each exact origin, such as `https://shares.example.internal,https://shares.example.internal:444`, during installation. Browser requests remain origin-checked; the WebApp does not trust forwarded host headers or wildcard origins.

On the Proxmox host, as root, from a reviewed checkout, manage the existing WebApp's allowlist:

```bash
bash deploy/update-web-origins.sh CTID --list
bash deploy/update-web-origins.sh CTID --add https://new.example.internal
bash deploy/update-web-origins.sh CTID --remove https://old.example.internal
bash deploy/update-web-origins.sh CTID --replace https://shares.example.internal https://shares.example.internal:444
```

Add preserves existing entries; remove preserves all other entries. Multiple origins can be supplied in one call. Duplicate additions and removing absent entries are no-ops. A list must contain 1–8 distinct exact origins without trailing slashes, wildcards, credentials, paths or default ports; removal of the final origin is refused. Listing and no-op changes do not restart the service. The updater reads the config with `pct pull` and edits it using Python 3 on the Proxmox host; it does not launch Node.js to validate or edit JSON. Actual changes retain a root-only backup on the Proxmox host under `/root/pveshare-web-origins.*`, push a candidate file, atomically replace the config and briefly restart the WebApp. Container commands have a 30-second timeout each. A legacy `write_origin` configuration supports single-origin changes; use the positional updater below to upgrade before adding multiple origins. The script reports the backup path; if restart fails, inspect the service and recover from that backup if needed. Do not run concurrent manual configuration edits. Registered nodes, application code and all unrelated config are preserved. The reverse proxy must protect every allowed origin; keep direct access restricted.

The original invocation (without a mode) remains available for upgrading older origin-gate code and replacing the complete allowlist:

```bash
bash deploy/update-web-origins.sh CTID https://shares.example.internal https://shares.example.internal:444
```


### Provision credentials in the WebApp

After creating a desired share definition, select **Provision credentials** in the assigned node's share row. Enter the SMB username and password in the dialog and submit. The WebApp forwards a bounded request to that node's pinned HTTPS API and root write broker; the credential guard verifies the current catalog revision and complete local absence before creating protected node-local credentials. The password is not placed in pmxcfs, the operation queue, WebApp persistent configuration, or the response. Existing credentials are never overwritten by this action; CLI adoption/update remains available for local review. Provisioning is not NAS authentication or mounting. The idle worker automatically queues eligible registration after provisioning; refresh and wait for the observed registration, then use the **Mount** switch. Inspect registration if it was blocked or failed.

**Transport:** fresh paired deployments protect the WebApp-to-node link with pinned HTTPS; the legacy explicit HTTP compatibility transport is unencrypted. Use HTTPS via trusted Traefik for browser access. Do not log request bodies at any proxy and restrict direct WebApp and node API access to trusted systems.



### Live controls and automatic registration


- The watcher identifies eligible new share registrations after credential provisioning, and new attachment registrations once the associated node share is registered. The guarded worker enqueues them under the existing standalone/native cluster queue contracts. It checks local metadata for potential registrations every 20 seconds while idle, then observes base state only when needed. It does not poll NAS connectivity or VM agents. No observation-triggered mount, unmount, attach, detach, or replay of failed/uncertain actions. Explicit Attach may first mount its dependency; experimental owner-change mounting is described below. Inspect registration to see a terminal result and explicitly retry a blocked/failed/expired/cancelled registration after review.
- All visible browser tabs refresh base inventory every ten seconds (plus after operations and when becoming visible). Mount and attachment switches are derived from observed mount/configuration states, not desired policy or a cached click. Attachment runtime is separately reported; unknown evidence disables controls.
- Always/Manual/Auto are per-node desired mount policies; the selector attempts guarded startup-only application on a registered share without changing its live mount. New Always registrations enable the startup unit without starting it. Auto uses the existing on-demand attachment startup mechanism; disable guest startup separately when no dependency should mount a share.
- The Edit dialog supports node-local SMB credential replacement using the guard's non-secret CAS token; existing sessions are unaffected until a subsequent mount. No secrets are returned or added to shared state. Standalone endpoint changes require verified decommission (no mount, credentials, unit, desired or actual dependencies) and require reprovisioning. Cross-cluster endpoint editing and in-place attachment identity editing are deliberately not enabled until multi-node/metadata replacement safety is validated. For a different attachment identity, remove the detached definition and add a new one.


### Assigned node checklist


Create a share using the Assigned nodes checklist (standalone requires the only node). A single desired definition is written with all selected node names, validated against verified membership. After creation and after adding nodes in Edit, the WebApp opens an SMB credential prompt for the selected currently reachable nodes. One submission sends credentials independently to each named node and reports successful/failed targets. Offline/unavailable assigned nodes remain desired; provision them when reachable. Each node's existing watcher and queue worker automatically register after local credentials are available. No credentials enter cluster config or queue; the same paired transport requirements apply.

Edit reads the authoritative catalog, so offline assignments stay checked rather than disappearing. Existing per-node mount policies are preserved; added nodes inherit the definition's default policy. Deselection is disabled for registered/unavailable nodes and the backend independently requires verified local decommission, no local/unknown-owner dependencies, no credentials, no mount, and no local service registration. Removing the final node is rejected. On clusters, each removal is routed to the node being removed and committed under the native lock with revision checks; an edit involving multiple removals can be partially saved if a later node rejects its removal. Refresh and inspect before retrying. Global/all-eligible-node definitions retain their existing distribution and cannot be converted with this checklist. Multi-node live validation remains outstanding.


### Guest selection and allowed migration nodes

Refresh guests to retrieve the cluster VMID, guest name and current owner from Proxmox. Select a guest; its owner is automatically checked and required. Other checked nodes are saved on the attachment as `allowed_nodes`, not as duplicate guest devices. Select a share; the attachment setup flow adds missing assignments for every checked node before saving, then asks once for missing credentials. The publisher validates membership, share assignment, type inferred from the VMID and actual owner again. Edit nodes changes the same revisioned attachment definition. Legacy definitions without this field retain prior behavior and do not opt in to migration-triggered mounts.

The cluster effects worker observes owner changes during idle discovery. An already-configured, desired attachment arriving on an explicitly allowed node can request one destination mount through the existing native queue, bound to both share and attachment revisions and rechecked against the live owner. Credentials and verified local registration must exist; Auto (on-demand) and Always permit this, Manual does not. No source unmount, automatic reattach, guest start, migration veto, or guest restart. Existing mounts and ordinary manual unmounts are not remounted. Pending arrivals expire after two minutes and initial worker observation is a baseline; transitions missed during worker downtime are not inferred. This is best-effort post-migration mounting, not a pre-migration hook or guarantee that a running guest sees a newly mounted bind path. Proxmox migration limitations still apply. Real multi-node migration validation is outstanding.

Update the existing standalone installation: `bash deploy/update-attachment-placement.sh CTID`. The guarded updater backs up node/WebApp code, requires an idle queue and no automatic registration intent, and restarts only project services. Cluster deployments must upgrade **all** nodes and the WebApp together before creating definitions containing the new field. Fresh installations already include these modules.


### Attachment-driven provisioning (WebApp)

Create or edit an attachment using any existing share definition and select its allowed nodes. The WebApp first reads the latest share catalog, extends selected-node assignments with the required nodes using the existing revision-checked share operation, then saves the attachment against the verified guest owner. Existing node assignments and policies are retained; no implied unmount, deassignment, credential rotation, or guest attachment occurs. These are separate guarded publications: if the attachment publication fails, successfully added assignments remain, and the UI reports the partial result rather than attempting a destructive rollback.

After the attachment is saved, the WebApp checks each selected, reachable node's credential readiness at the current share revision. If credentials are missing on multiple nodes, it asks for the SMB username/password once and submits the same input separately to each missing node through the existing guarded provisioning API. Provisioned nodes are skipped, and invalid/unverified credentials require review. Offline nodes keep their desired assignment but need provisioning once reachable; reopen Edit nodes and save to recheck. Cancelling the prompt retains the desired definition; the watcher registers as soon as required local credentials are ready. No credentials are copied from another node or stored in the shared catalog. Use the paired transport and restricted proxy ingress.


### Explicit Attach and mount dependencies

When the operator switches Attach on, the WebApp checks the share's current owner-local observation. If the share is registered and its mount is absent, Auto or Always allows a guarded share-mount request; the WebApp waits for success before publishing attachment intent and queuing attach. Manual policy requires an explicit mount from the Shares tab. Unknown/conflicting evidence blocks the workflow. If mounting succeeds but a later attachment step fails, the mounted share is retained and the partial result is displayed. The normal stopped-guest and identity checks still apply at execution. Polling never triggers mounts, and no guest start is blocked.


### Removing shares and attachments from the dashboard

- **Remove attachment** disables its desired startup policy, removes the managed startup unit, detaches the device if configured, and removes the attachment definition. An actual device detach requires a stopped guest; removing an already-detached definition does not. The executor still verifies no device configuration, mapping, startup unit or known live runtime attachment remains. Unknown VM runtime is not proof that a device is unmounted inside the guest. The system never stops a guest. Each step must succeed before the next runs. Partial progress is retained for inspection, and known blocked-operation reasons are shown.
- **Delete share** removes the desired catalog definition, not NAS data. First remove every attachment that references it, switch off the mount and disable startup (Manual or Auto). The action removes verified local registration and credentials if present, then deletes the desired JSON under the catalog/queue locks. Pending/uncertain work and unverified local remnants block deletion. Absent shares with provisioned credentials must finish registration/decommission or undergo local administrator review first. Operation history and the empty mount directory are not deleted.
- For selected-node cluster shares, decommission and deassign every other node first, then delete from the final assigned node. Deletion of all-eligible-node cluster shares is not enabled. Live multi-node testing remains outstanding.
- Existing standalone installations can apply this update using `bash deploy/update-attachment-placement.sh CTID`. The updater backs up files and checks queue idleness before restarting services.


## Guest attach workflow and manual validation (standalone)

Update an already installed standalone WebApp from a reviewed branch checkout:

```bash
bash deploy/update-attachment-placement.sh CTID
```

The updater verifies the release manifest, requires an idle queue and explicit UPDATE,
backs up host and CT files, and updates the installed CLI plus API/worker/WebApp.
It does not start/shut down any guest other than restarting the WebApp service.
Do not install on a clustered node for this feature slice.

Use an expendable VM (not a production VM or the manager CT), an existing registered
share with a verified host mount, and a known empty guest mount path. Do not use
concurrent Proxmox administration, backup, migration, or power actions while testing.

1. Create a definition; wait for automatic registration. With VM stopped click
   Attach. Confirm native device present and VM remains stopped.
2. On a running disposable VM, choose Attach, decline shutdown, then decline
   deferred staging. Confirm no power/config change.
3. Repeat, decline shutdown, approve staging. Confirm the VM remains running,
   WebApp reports Pending restart, and `qm config VMID` shows the new device while
   `qm config VMID --current 1` does not. Test cancellation before full power cycle.
4. Stage again; stop/start manually through Proxmox. Refresh and verify pending
   disappears, current config includes the device, and the guest remains running.
   A guest-internal reboot is not guaranteed to apply pending VirtIO-FS hardware.
5. On another running disposable VM approve graceful shutdown/attach/start;
   inspect the operation history and verify it returns to running. A graceful
   shutdown timeout is uncertain; no forced stop, blind retry or automatic
   recovery from partially changed devices. If no device mutation happened,
   the worker attempts to restore the prior running state when verified safe.
6. In the Linux VM, open Guest setup, copy the manual mount command, inspect
   `findmnt -t virtiofs`, and verify the desktop symlink. Review optional
   fstab entry before adding it once. A verified host device does not prove
   that data is mounted in the guest. No guest agent write or SMB credentials.
7. For a disposable LXC, approve graceful restart, verify its bind mount.
   Declining shutdown retains desired intent only; native deferred LXC
   configuration may hotplug, so it is intentionally not implemented here.

The manager never installs a pre-start veto or hook and will not force-stop a
guest. Native Proxmox may itself fail to start a guest if a configured mapping
or bind path becomes unavailable; a later NAS outage can also expose an
unmounted host directory if it exists. Pending staging does not reserve
NAS availability. Avoid using a staged attachment across node migration
until verified. No live PVE validation has been performed by the developer.


## Optional Linux VM guest agent

This feature adds a guest-only HTTP listener at TCP 8081 in
the existing unprivileged WebApp process. It does not add node polling processes,
SSH access, guest power controls or startup hooks. It is disabled by default.

From a clean reviewed checkout on the Proxmox host, as root:

```bash
bash deploy/update-guest-agent.sh CTID https://agent.example.internal
```

Use the actual dedicated HTTPS origin you will configure in Traefik. An exact
lowercase canonical origin, without a path or default port, is required.
The script requires ENABLE and the existing guarded updater's UPDATE confirmation.
It installs the host broker and WebApp changes, retains backups and creates the
separate root-owned agent endpoint configuration. Do not route guest traffic to
8080 or 9080. Restrict guest networks from directly accessing the administration
listener and private Proxmox API: the existing origin checks are **not**
authentication. Configure Traefik's agent router to port 8081 only, with a valid
TLS certificate, no authorization-header logging and rate limiting. Restrict
direct access to 8081 to Traefik, as tokens traverse the proxy-to-CT private HTTP
link. Keep the administrative hostname behind its existing authentication.

Example conceptual Traefik dynamic configuration (replace host and CT address):

```yaml
http:
  routers:
    pveshare-agent:
      rule: Host(`agent.example.internal`) && PathPrefix(`/api/v1/agent/`)
      entryPoints: [websecure]
      tls: {}
      service: pveshare-agent
  services:
    pveshare-agent:
      loadBalancer:
        servers:
          - url: http://WEBAPP_CT_IP:8081
```

No guest-agent traffic uses the administration route. All agent endpoints require a per-VM bearer token. The fixed GET
`/api/v1/agent/install.tar.gz` route serves only the root-owned installer bundle
(no credentials or VM-specific data). Management
traffic continues on port 8080. The existing `/api/v1/agent/` Traefik path rule
covers the download as well. The enrollment dialog supplies the bundle SHA-256
over the administration connection.

Already enabled the agent API? Apply the updated payload without changing
the configured endpoint or rotating tokens:

```bash
bash deploy/update-attachment-placement.sh CTID
```

The updater builds the fixed bundle from the checksum-verified repository
files; refresh the browser after the WebApp restart.

After enabling, open a Linux VM attachment's **Guest agent** dialog, enroll
the VM, copy the token shown once, copy the generated download-and-install
command into the VM, and configure Automatic for the required attachments. Follow [guest-side install and validation](../guest-agent/README.md).
The guest agent policy store and hashed tokens live at
`/var/lib/pveshare-web/guest-agents.json` in the CT. Preserve it in private
backups; status reports are in memory and lost when WebApp restarts. Revocation
stops future configuration access but intentionally does not unmount existing
guest filesystems. To remove access cleanly, disable each policy and check
unmount status before revoking. Do not remove server config or the registry
while a guest is expecting automatic management.

Native device/mapping and host mount checks are targeted metadata reads; no
full inventory refresh is required on each pull. Cluster mode and noncanonical
legacy VirtIO-FS tags are intentionally unsupported in this initial release.

## Shared read/write SMB permissions and updating existing mounts

New SMB mounts keep root ownership but request `file_mode=0666,dir_mode=0777`
so attached Linux guests do not require matching numeric UIDs/GIDs. This
intentionally permits every local identity that can reach the RW share to
write, subject to the mounted SMB credential's NAS permissions. Regular files
do not receive execute bits under this mode. If the server supplies Unix
ownership or mode metadata, verify the actual presented permissions; these
modes may not override server-supplied metadata. No NAS ACLs are modified.
Guest read-only mount settings continue to apply locally; they are not a
security boundary against a guest administrator.

For an existing standalone installation, update the checkout and run
`bash deploy/update-attachment-placement.sh CTID`. This updates the node CLI
and its guarded-operation compatibility checksum. It does not remount active
shares. Schedule downtime for all consumers of the share, including attached
VMs/CTs, and shut them down gracefully. Verify no other applications or storage
consumers are using it, that the operation queue is idle, and prevent concurrent
admin/guest-start operations. The WebApp's guarded unmount refuses managed
attachment references; for planned maintenance with stopped consumers the
existing root CLI supports a normal unmount without deleting definitions:

```bash
pveshare unmount SHARE </dev/null && pveshare mount SHARE
```

Never use lazy unmount, force or terminate mount users for this update. If the
normal unmount fails, stop and investigate. Verify the correct CIFS mount and
presented mode before restarting consumers so they reference the new filesystem,
not a stale old mount. Repeat for each relevant node/share. This is a manual
maintenance procedure; no guest startup veto or automatic remount is added.


## Experimental paired node transport (security branch, offline pairing)

Fresh installation now uses paired HTTPS by default. The instructions below are for manual migration of existing legacy installs. Enable administrator authentication on the existing WebApp before activating the new write-enabled WebApp runtime. No automatic downgrade or mixed transport.

The WebApp still listens over HTTP on 8080 and Traefik HTTPS is unchanged.
Node API port 9080 changes to authenticated HTTPS only when explicitly activated.
Each node has an independently generated TLS certificate (stable TLS name
pveshare-node.invalid, verified certificate pin) and random machine token.
The node keeps only the token hash; the WebApp keeps the token and cert in a
root-owned group-readable configuration file. Systemd credentials deliver the
node private key and hash to the unprivileged node API. No credentials enter
pmxcfs or browser responses. Existing guest-agent tokens are unchanged.

For a supervised maintenance window on an existing deployment, with all nodes
currently registered and all operation queues idle:

1. On each node, run `bash deploy/paired-node-transport.sh prepare-node`.
   Privately transfer each printed pairing export FILE to the Proxmox host
   hosting the WebApp CT using an already trusted administrator channel.
   Never publish the pairing file, place it in Git, or paste it into chat.
2. Pause management ingress and the WebApp, ensure no concurrent operations or
   native guest/mount changes. On each node run
   `bash deploy/paired-node-transport.sh activate-node`.
3. On the WebApp host run
   `bash deploy/paired-node-transport.sh activate-web CTID PRIVATE_PAIR_FILE...`.
   Supply one pairing file for every existing node; no new members on cutover.
   The scripts preserve original code/configuration in root-only backups.
   Incomplete cutover deliberately does not fall back to HTTP.
4. Review service status and use the usual dashboard to verify all nodes
   previously registered become current. Do not run write/attack tests until
   separately authorized. This procedure and transport have not been live-tested.
5. Retain sensitive backups and pairing exports only in protected storage.
   Once recovery is no longer required, remove unnecessary copies. Treat them
   as credentials.

If recovery is required, keep ingress paused; restore the backed-up node
node_api_http.py and remove only the created paired.conf drop-in, then
daemon-reload/restart the node API. Restore backed-up WebApp nodes.json and the
three backed-up JavaScript files, remove the new node-trust.json explicitly
after retaining private evidence, and restart the WebApp. Restore the legacy
mode only on the original trusted private network. Review all nodes together
before reopening ingress. No automatic rollback.

Optional online invitations and signed endpoint refresh are described below.
Pending: automatic network-event triggering, node UUID lifecycle management,
coordinated cluster migration support. Supervised certificate/token rotation is described below.
Manual configuration changes to node endpoint addresses require operator
review and WebApp restart. Paired standalone-to-new-cluster migration uses the guarded two-phase procedure above; live validation is still outstanding.


## Optional WebApp administrator password (no username)

Enable on an existing WebApp CT (standalone or clustered, including paired HTTPS):
```bash
bash deploy/update-web-admin-auth.sh CTID
```
The setup prompts twice for a password (12–256 UTF-8 bytes, no NUL); do not
put it in shell arguments or Git. Existing deployments remain unchanged until
this explicit setup. Re-running the script preserves the current password;
use `--reset-password` for root-assisted recovery, including when the password
is forgotten. The WebApp will restart; no node services, guest mounts, guest
tokens, share credentials or Traefik configuration are changed.

The root-owned marker `/etc/pveshare-web/admin-auth.enabled` requires the
gate at startup. A service-owned, mode-0600 salt and PBKDF2-HMAC-SHA256 verifier (600,000 iterations) at
`/var/lib/pveshare-web/admin-password.json` persist across restarts and CT
migration. Missing/malformed verifier with marker present refuses startup.
There are no persisted browser sessions: password changes, process restarts
and root resets invalidate all sessions. At most 32 sessions; 30-minute idle
and 12-hour absolute server-side expiration. Five incorrect password attempts
cause a 60-second global cooldown; only one password derivation runs at a time.
The global bound trades potential login denial of service for homelab resource
protection. Dashboard polling counts as activity. The browser cookie is
HttpOnly, SameSite Strict, and Secure for sessions issued from configured HTTPS
origins. Login/change/logout require the existing exact allowed browser origins
and same-origin UI header. Keep Traefik authentication in place; HTTP origins
are kept compatible for trusted LAN use, but are unencrypted and expose passwords
and cookies to network interception. Prefer HTTPS from both inside and outside.

Static UI and the existing minimal operational health endpoint remain public.
Dashboard and browser management APIs require an authenticated session when
enabled. Legacy opt-in private node registration and the separate guest machine
listener keep their independent protocols; the node API uses the existing node
transport authentication. This does not implement automatic node enrollment.

In the WebUI choose **Change password**, supply the current and new passwords
and confirm; sign in again. **Sign out** removes the current server-side session.
For manual validation, check login from the normal HTTPS URL, password change,
logout, and a private browser session. Do not run attack tests without approval.

Recovery: with ingress paused, use the same script with `--reset-password` to
recover access. If code rollback is necessary, restore backed-up dashboard files
and the corresponding verifier/marker as a consistent set while the WebApp is
stopped. Rolling back to a revision without the password gate re-exposes direct
management access: restrict ingress first; never silently downgrade. Keep
private backups protected and remove obsolete verifier copies when no longer
needed. This implementation has not been live-tested.

For low-memory LXC deployments, preflight origin validation runs on the Proxmox
host rather than starting a second Node.js process inside the CT. Preliminary
container commands have a 15-second timeout and progress messages. The initial
experimental scrypt verifier format (schema 1) requires a root-assisted password
reset to upgrade to the low-memory verifier format (schema 2); no automatic
fallback to the old KDF is attempted.


## Node enrollment through the WebUI (experimental paired transport)

Required: the existing administrator password gate and paired HTTPS transport.
Enable on the WebApp host, using the actual private node management network:
```bash
bash deploy/update-node-enrollment.sh CTID [--flexible|CIDR[,CIDR...]] [HTTPS_MACHINE_ORIGIN]
```
Flexible mode (new-install default) accepts RFC1918 private IPv4 destinations
only; strict mode accepts one or more explicitly configured private IPv4 CIDRs
(/16–/32). Existing policy is preserved unless a new policy is supplied explicitly.
If the HTTPS origin is omitted the script reuses the
existing guest-agent HTTPS endpoint. The same Traefik machine router must
forward to CT port 8081; if no guest router exists, configure a dedicated
TLS router to that port. The browser router remains on port 8080 and retains
its authentication. Do not bypass browser authentication. The machine endpoint
must allow bearer requests without interactive Traefik authentication; the
new machine routes include POST /api/v1/nodes/enrollment/redeem and the
signed address challenge/announcement endpoints below. Guest routes
and credentials remain separate. No additional process or database.

The WebUI Nodes table shows Paired, Enrolled, Invitation pending, Revoked or
Not enrolled. Root-configured nodes (including the anchor) cannot be revoked
through online enrollment; coordinated offline recovery is required. Supervised
rotation of their identity is supported.
A standalone installation can display its paired identity but cannot invite a
new member until a verified quorate cluster exists. Use the guarded standalone-to-new-cluster migration procedure above for an existing paired installation. Live validation remains outstanding.

For a new host already in the verified cluster, install the node-only runtime
using the existing `bash deploy/install.sh --clustered-node` command and choose
**manual** when asked for the legacy enrollment URL. Do not install another
WebApp CT. Pause management changes on that node and run:
```bash
bash deploy/paired-node-transport.sh prepare-node
bash deploy/paired-node-transport.sh activate-node
```
Retain the private pairing export securely. In the HTTPS WebApp, click Enroll
next to the verified online node, enter its management IPv4 and generate an
invitation. On that node, from the checked-out repository, run the displayed
command:
```bash
bash deploy/enroll-paired-node.sh https://your-machine-origin
```
The command asks for the private pairing export path and the invitation token
at hidden input. It verifies the export matches the local certificate and
token hash, sends it only over certificate-validated HTTPS (no redirects or
proxy environment), and reports the enrollment result. Never paste tokens or
pair exports into chat, logs or Git.

Invitations are 256-bit bearer secrets, stored only as hashes in memory for ten
minutes, bound to the node name and exact approved IPv4; consumed before a
valid redemption attempts network verification. If it fails, issue a new
invitation after inspecting status; if the client times out, check the UI first.
Only a password-authenticated HTTPS browser origin can administer invitations.
Redeeming checks the immutable anchor's fresh quorate roster, the candidate's
pinned HTTPS certificate and token, and matching cluster evidence/catalogs.
The WebApp only dials the approved private IPv4 on fixed port 9080; no DNS,
redirects, caller-selected paths or ports. A single enrollment operation is
allowed at once. Root-paired trust stays in its existing protected configuration.
Dynamically enrolled nodes are saved with their cert/token in
`/var/lib/pveshare-web/paired-registered-nodes.json` (service-owned 0600).
Keep that state private and preserve it through CT migration/backups.

Dynamic-node writes additionally require fresh, matching cluster observation
from the dashboard collector (maximum 90 seconds); refresh the dashboard
after enrollment or a registry change. No background polling is added. Revoking
a dynamic node immediately removes its trust and routing for future requests;
it does not cancel in-flight operations, remove catalog assignments, stop guests,
or unmount shares. A revoked node still in the roster may be invited again only
by an administrator, with a new private key and token. Follow the local node
retirement procedure below to disable the API itself. Fixed-node revocation and
standalone-to-cluster conversion requires the guarded migration procedure above.
Existing configured names cannot be re-enrolled through invitations, but may
refresh their addresses using their existing certificate key as documented below.

Recovery: keep management ingress paused, restore the backed-up WebApp code and
configuration together while stopped. Preserve the dynamic state file and private
root trust. A rollback to a pre-enrollment revision loses dynamic routing; do not
silently fall back to HTTP or delete state. Review enrolled nodes before rollback.
Never run legacy migration or deployment utilities over an enabled paired registry
without checking their compatibility. This feature has only been statically
reviewed; multi-node deployment and actual enrollment have not been live-tested.


## Signed node address refresh and optional CIDRs

Update the WebApp payload with the same enrollment updater. Existing strict
policy is preserved when no policy argument is supplied:
```bash
bash deploy/update-node-enrollment.sh CTID
```
To explicitly switch to flexible mode:
```bash
bash deploy/update-node-enrollment.sh CTID --flexible
```
To switch to strict mode or change the allowlist:
```bash
bash deploy/update-node-enrollment.sh CTID CIDR[,CIDR...]
```
The updater shows the policy change and asks for ENABLE, retains the existing
HTTPS machine origin, and refuses a policy that excludes saved effective
dynamic node addresses or trusted address overrides. Fixed original root
endpoints remain explicitly trusted; all new announcements must satisfy the
selected policy. Flexible mode allows RFC1918 IPv4 only, not public, loopback,
link-local, or CGNAT addresses. Strict mode is additional SSRF defense; both
modes still require cryptographic authentication and pinned TLS verification.
Use Tailscale subnet routing or equivalent private routing as appropriate.
No additional ports or services are required.

In Nodes → Manage enrollment, the WebUI displays the currently registered
address and a copyable command. On an existing paired/enrolled Proxmox node,
from the repository:
```bash
bash deploy/announce-paired-node-address.sh https://your-machine-origin NEW_LOCAL_IP
```
The new management IPv4 must already be configured on that host; the helper
does not edit network interfaces or routes. If the local API bind changes,
it asks for UPDATE, backs up the existing API config, changes only the bind
and restarts only pveshare-api.service. Existing guest startup, mounts, queue,
guest credentials, certificates, and node tokens are not modified. If the new
address is already in api.conf, omit the optional IP argument to announce it
without restarting the node API. If the rebind succeeds but the announcement
fails, the WebApp retains its prior address; inspect service and route, then
retry the helper with the configured IP. Do not restore an unreachable address
blindly. Keep the printed root-only config backup for supervised recovery.

The machine listener (existing port 8081 behind HTTPS) accepts two bounded
POST endpoints: /api/v1/nodes/address/challenge and
/api/v1/nodes/address/announce. The 60-second nonce is kept only in memory
(one per enrolled node; no persistent challenge or polling). The helper signs
the protocol version, exact machine origin, node name, proposed IPv4 and nonce
using the existing local TLS private key through OpenSSL. The key is never
transmitted. The WebApp verifies the signature against the currently trusted
certificate, consumes the nonce once before any outbound request, then dials
only the validated new IPv4 using the existing node API port, existing
certificate pin and bearer credential. A configured anchor can recover at a
new address using its existing key and current standalone/quorate evidence.
Other nodes must still match the trusted anchor's current quorate cluster
roster and catalog evidence. Conflicting addresses and invalid/expired proofs
are refused; new routes are committed only after verification. An unchanged
address is acknowledged without a dial. In-flight operations are not cancelled.
Dynamic writes require a fresh dashboard observation after a registry change.

Effective address overrides are saved atomically together with existing dynamic
enrollments in registry schema version 2. The original root-paired trust
configuration and certificates remain unchanged. Schema version 1 is accepted
and upgraded when state changes. A rollback to the old registry code must
restore compatible backed-up state (the updater retains a root-only registry
backup if one existed), and may lose newer address registrations:
pause ingress and inspect rather than downgrade silently. The update is
node-initiated and on demand; no automatic interface-event hook is installed.
It is suitable for an explicit network change workflow without re-enrollment.
Standalone-to-new-cluster migration compatibility is implemented in the guarded migration procedure above. No live security tests have been performed.


## Supervised paired node certificate and token rotation

Update the WebApp using `bash deploy/update-node-enrollment.sh CTID` (the
existing network policy and machine origin are preserved). No additional
listener, service, or network is required. The existing HTTPS machine router
to port 8081 must also forward POST /api/v1/nodes/rotation/stage and
/api/v1/nodes/rotation/commit. Do not route browser management through that port.

Pause management operations and all concurrent topology changes. On the HTTPS
WebApp, Nodes → Manage enrollment → Rotate node identity generates an
administrator-authorized invitation valid for ten minutes before staging.
On the selected paired Proxmox node, update the repository and run the
displayed command:
```bash
bash deploy/rotate-paired-node.sh https://your-machine-origin
```
Type ROTATE and paste the invitation at the hidden prompt. The helper generates
a fresh RSA private key, server certificate, and random bearer token locally.
It signs the exact origin, node name, invitation, and replacement material
digests with the existing node private key. No private key crosses the network.
The WebApp verifies the signature and current pinned TLS/bearer identity before
durably staging the candidate. Only then does the helper stop the node API,
rename its credential directory and start the node API with the new identity.
The WebApp verifies the new pin, bearer and membership evidence at the
already-registered address before committing the replacement. No plaintext
fallback, guest restart, mount change, or queue cancellation occurs.

Only one staged rotation is allowed globally; address changes and enrollment
are blocked while staged. Emergency revocation of a dynamic node remains allowed,
including a staged target (both old and proposed identities are then retired). An unredeemed invite may be cancelled or
replaced. Once staged, it is deliberately not cancellable from the UI: cancellation
could race the node cutover. It does not expire mid-cutover. If interrupted,
leave the root-only /etc/pveshare-api/rotation directory intact and run:
```bash
bash deploy/rotate-paired-node.sh --resume
```
No new invitation is needed after a successful stage. If staging was rejected
before the WebApp saved it (e.g. invitation expired), obtain a fresh invitation
only after confirming no staged state exists. A root administrator must inspect
and securely remove the abandoned local transaction before starting over.
Never delete a staged transaction or restore the old node identity after a
successful commit. If the transaction files were lost, or the old identity or
new certificate is no longer usable, coordinated offline recovery of both
sides is required; do not lower TLS protections or rerun initial pairing.
A successfully confirmed commit removes the local transaction secrets; an
interruption during cleanup may leave a root-only .rotation-complete.* directory
that can be removed after verification. Existing queued operations are not
cancelled; refresh the dashboard before resuming management.

Registry schema 4 retains effective credential overrides, a staged candidate,
a bounded per-node commit receipt (invitation digest), and retired identity digests
in the existing 0600 state file. Schemas 1–3 continue to load. Fixed root configuration
remains immutable but the effective trust for rotated nodes comes solely from
the registry; preserve and protect that file and its backups. Old root-pairing
exports and prior backups may contain obsolete credentials; keep private.
A WebApp downgrade without coordinated recovery can restore stale trust;
never downgrade blindly. Rotation requires a reachable old certificate and
the old private key; this is planned rotation, not compromise recovery or
expired-certificate recovery. No periodic task or automatic rotation is added.
This workflow is statically reviewed only; deployment and live verification
remain operator-supervised.


## Node trust revocation and local API retirement

WebApp trust and the node's own listener are separate security boundaries.
Revoking a dynamic node removes its routing/trust and deletes pending
invitations, address challenges and rotation state for that node. In-flight
network requests and previously submitted jobs cannot be recalled; stop concurrent
management activity first. A registry replacement prevents older inventory
collectors from initiating new dials or returning stale snapshots. If another
registry operation is in progress, retry revocation after the busy response.

Update the WebApp with `bash deploy/update-node-enrollment.sh CTID`.
In Nodes → Manage enrollment, copy the local retirement command before
clicking **Revoke node**. Revocation does not need the target node online.
On the selected Proxmox host, from the updated repository, run:
```bash
bash deploy/retire-paired-node.sh EXPECTED_NODE
```
The root-only helper verifies the local node name and paired API service,
takes the rotation lock and requests RETIRE confirmation. It stops and disables
only pveshare-api.service, then moves the root-only active identity and any local
rotation transaction into a private archive under /etc/pveshare-api. This
prevents ordinary API restarts with retired credential files. It does not
uninstall the broker, cancel queue work, change the Proxmox cluster, alter
NAS credentials, unmount shares or affect guest startup. Keep the archive
private and do not restore retired credentials. If interrupted, rerun the helper
after inspecting the stopped service and any printed private archives.

For emergency isolation of a root-configured node (including the anchor), the
same local helper stops the listener; online WebApp revocation is deliberately
not available for those nodes. Taking the anchor offline may make all cluster
inventory unavailable. Recover the root trust through a coordinated offline
procedure; do not use the dynamic re-enrollment steps for it.

For a revoked dynamic node that is still a verified online cluster member,
return it to service with a new key, certificate and bearer:
```bash
bash deploy/paired-node-transport.sh prepare-node
systemctl enable --now pveshare-api.service
```
The existing paired systemd override remains installed; do NOT rerun
activate-node. Generate a fresh invitation from the HTTPS WebApp and run its
enroll-paired-node.sh command using the new private pairing export. Do not
reuse a retired export. Verify the new node becomes Enrolled after refreshing
inventory. If no longer a Proxmox cluster member, it cannot be invited.

Registry schema 4 records SHA-256 digests of retired certificate public keys
(SPKI DER) and bearer tokens, without saving new raw retired secrets. Matching
either digest prevents enrollment or rotation, even under a different node name.
Successful rotations also retire the previous effective identity. Schema 3
migration can recover the original root or dynamic identity when an override
exists, but cannot reconstruct identities removed before this feature.
Some obsolete credentials remain in immutable initial configuration, registry
base rows and historical backups; they are not effective trust. Protect those
files and securely manage backup retention. A bounded 1024-entry history reserves
24 slots for emergency dynamic revocations; new enrollment and rotation are
refused near the limit rather than silently evicting old digests. The home-lab
history is expected to remain very small. Do not clear history or downgrade the
registry to bypass the rejection; use supervised maintenance if needed.
The root-paired anchor is not remotely revocable; its offline replacement and
compromise recovery are separate from this feature. No live validation has been
performed.


### Security-preserving paired migration details

The same two-phase `deploy/migrate-to-cluster.sh` command now accepts
`paired-https` with the password gate enabled. The effective registry must have
exactly the original anchor, no dynamic nodes and no staged rotation. The node
name, effective IP and CT IP must still match; migrations and endpoint changes
must not be combined. A previously rotated key or signed address override is
permitted if it matches the current local node identity and API binding. The
existing paired systemd override is verified byte-for-byte; unknown overrides
are rejected. This does not create the Proxmox cluster or edit Corosync.

Preparation records the local identity digest and fingerprints of the paired
trust, enrollment network policy, effective registry (including retirement
history), password verifier, guest-agent configuration and registry, and guest
bundle. Private copies of existing WebApp security files are placed in
`/root/pveshare-cluster-migration/web-security` using numbered names in the
same order as SECURITY_FILES in the migration source; original paths, modes,
ownership and SHA-256 fingerprints are recorded in state.json. The node
identity and paired systemd override are in original.tar. Protect the entire
directory as secret-bearing. Do not restore obsolete trust or password
verifiers blindly. Only the two cluster flags in nodes.json change on the
WebApp. The node API continues to use paired HTTPS; browser HTTP/Traefik HTTPS,
machine origin, authentication settings and CIDRs are unchanged. In-memory
sessions and unredeemed invitations are invalidated by the WebApp restart.

The script serializes each phase with the local credential rotation lock and
refuses mismatched fingerprints or pending transactions. Between phases, no
concurrent administrative changes are allowed. During apply the existing
native cluster lock and queue checks must pass. Before starting the queue
worker, the script validates the current certificate and token (including
effective rotation overrides) and a pinned read-only node catalog request,
with the WebApp stopped to avoid a second Node runtime on a memory-constrained CT.
It then starts the WebApp and checks readiness and the enabled password gate;
it does not request an administrator password or transmit one via direct HTTP.
After successful apply, manually sign in through the existing HTTPS URL,
refresh the inventory and confirm one verified clustered node. Keep guest
startup and NAS mounts unchanged. Reopen normal ingress only after review.
The paired migration has been statically reviewed, not executed or live-tested.

This preserves original singleton-to-new-cluster limitations. Joining an
existing cluster, changing anchor, moving the WebApp CT or recovering a
compromised identity requires a separate coordinated procedure. Do not run
migration on a working standalone host unless you actually intend to create a
cluster. No automated downgrade or data restore is provided.

## Secure deployment defaults and login throttling

For the already paired, password-protected CT with node enrollment enabled,
update from the reviewed branch on the WebApp host:

```bash
git pull --ff-only
bash deploy/update-node-enrollment.sh CTID
```

Omit optional CIDR and endpoint arguments to retain the existing configuration.
The updater backs up the WebApp and restarts only its service. Existing node
certificates, administrator verifier, guest enrollment state and mounts are not
replaced. Confirm `ENABLE` only after pausing management operations.

A write-enabled WebApp now refuses startup without a valid administrator
verifier and marker. Legacy installations must enable the administrator gate
before updating. The fresh installer no longer opens an anonymous write
listener. Node API HTTPS remains independent of Traefik HTTPS.

Login failures are limited by the actual socket peer (five failures per
one-minute cooldown, bounded 128-entry in-memory history; entries expire after
five minutes). Password changes use a separate authenticated-session bucket.
Only one password derivation runs at once. Forwarded IP headers are deliberately
not trusted: clients behind the same Traefik address share a login bucket.
Use CrowdSec/Traefik to rate-limit individual remote clients at the edge.
This is not a distributed brute-force prevention guarantee.

The fresh installer now includes the guest-agent bundle and machine-origin
configuration, node invitation registry and administrator password setup.
Cluster guest-agent operations remain unsupported until guest lifetime identity
and migration authorization are implemented. No guest startup veto is added.


### Queue preparation attestation

On **each existing paired node**, while management is paused, run
`bash deploy/update-queue-approval.sh` from the same reviewed checkout.
It creates a dedicated root-only 32-byte key, backs up the broker and replaces
only the socket-activated web-write broker. Fresh installs create the key
automatically. Previously prepared browser approvals must be prepared again;
persisted operations and local root CLI/worker digests are unchanged.

Browser queue preparation now returns a broker-issued HMAC over the canonical
request digest and a five-minute time window. Enqueue accepts the current or
previous window (maximum validity ten minutes) and converts the verified
approval back to the internal queue digest. This proves the broker prepared
the exact request, not that a human clicked a button. Existing authorization,
revision and queue deduplication checks still apply. Missing or unsafe key
files fail closed for prepare/enqueue. Retain the key only on the node; no
Traefik or guest changes. Do not run concurrent broker updates.

## Guest lifetime identity upgrade (paired deployments)

A guest VMID is not a lifetime identifier. New attachments and guest-agent
tokens require a native user-managed Proxmox tag of the format
`pveshare-id-VMID-32hex`. Generate a fresh tag on the Proxmox owner:

```bash
python3 -B /opt/pveshare-api/guest_identity.py new-tag VMID
```

Add the single printed tag in the guest's Proxmox UI (keep unrelated tags).
Remove any previous Share Manager identity tag before adding a new one.
The marker contains no secret. Only the trusted PVE configuration is read;
the identity is a SHA-256 digest of guest type, VMID, tag, and VM generation
ID where available. It does not contain node name or IP and may survive
normal intra-cluster migration. Do not edit the tag during migration.

### Existing standalone deployment

After the previous queue approval update, run:

```bash
git pull --ff-only
bash deploy/update-guest-identity.sh CTID
```

The updater pauses management ingress and queue worker, refuses active or
uncertain operations, backs up code and guest-agent enrollment state, and
installs the node and CT payload. It pauses at RESUME so the operator can
adopt existing attachments from a second root terminal. No guest, device,
mount, credentials, paired trust or admin password is changed. Existing
unbound records remain visible but attachment changes and automatic
registration are blocked. Native guest startup is not vetoed.

For each original guest, add its fresh tag in Proxmox, then adopt each
existing attachment on its current owner:

```bash
python3 -B /opt/pveshare-api/attachment_manager.py list
python3 -B /opt/pveshare-api/guest_identity.py adopt ATTACHMENT_ID
```

Adoption requires explicit per-attachment confirmation, paused local
management/worker services, and no active broker instances. In a cluster,
pause management on ALL participating nodes and prohibit migration/native
configuration changes during adoption. Backups are root-only. Adoption
changes only the legacy record and desired attachment revision, invalidating
previous queue requests. Stale already-bound records cannot be rebound:
retain for operator review and explicitly remove/recreate only after
independently verifying native mappings and devices. Never paste an old
marker into a replacement guest to recover the binding.

Return to the update terminal and type RESUME. In the WebUI rotate legacy
guest tokens and review/reapply their automatic/manual/read-only policies.
The legacy token schema is readable but all unbound old tokens are refused;
policy inheritance across a changed instance is deliberately disabled.
Existing guest mounts are not removed by the token rotation.

New installations use the same guest identity module automatically. Before
creating a new attachment, generate/add a tag as above. The WebUI validates
the selected identity again during creation, and the root worker and local
CLI verify it before effects, including native guest operations. No
background identity service or periodic full configuration scan is added.

### Cluster update

Stop the WebApp first and pause all management, migration and native guest
changes. Run `bash deploy/update-guest-identity.sh --node-only` on every
participating node; each leaves its management services stopped. Adopt
existing attachments on their owner while all services are paused. Once
every node is updated, start the three project units on each node:

```bash
systemctl start pveshare-write-broker.socket pveshare-api.service pveshare-queue-worker.service
```

Then `bash deploy/update-guest-identity.sh --web-only CTID` on the WebApp
host. The cluster guest-agent lookup uses the trusted anchor roster, then
fetches owner-local configuration and verifies the instance. The agent uses
the same token on normal migration; unavailable anchor/owner or changed
identity fails closed. Cluster agent support has not been live validated.

### Lifecycle limitations

PVE administrators can copy tags or restore them from a backup. A clone
to a different VMID cannot use the source tag; a same-VMID restore that
reproduces the exact tag and VM generation ID (or an LXC restore with the
same tag) cannot reliably be distinguished by this marker alone. Before
restoring/replacing a guest, pause Share Manager, remove the old reserved
tag from the restored configuration, and review/remove inherited native
mount devices/mappings and old attachment records before allowing
Share Manager operations. Use a fresh tag and new definitions; revoke old
guest tokens. This is not a native lifecycle hook and cannot prevent mounts
that PVE itself restores. Native concurrent lifecycle changes are not
serialized by our independent locks; do not race them with management
operations. No guest startup veto is introduced.

Use the new coordinated updater, not the historical
`update-attachment-placement.sh` or `update-guest-agent.sh` payload
wrappers for this release. No live tests were executed for this update.


### Machine listener health check (Traefik)

The browser listener (8080) and machine listener (8081) expose
`GET /api/v1/health` directly to trusted proxy health checks. The machine
listener returns only `{"ok":true}` with HTTP 200; it performs no guest
authentication, enrollment, node access or synchronization, and does not
consume an agent request slot. All other machine endpoints retain their
existing authentication and limits. This is liveness, not proof that the
Proxmox nodes or NAS are reachable.

After the guest lifetime identity upgrade, pause administration and enrollment,
then update the WebApp from the reviewed checkout:

```bash
git pull --ff-only
bash deploy/update-agent-health.sh CTID
```

The updater verifies the previous module, backs it up, replaces only that
module and restarts the WebApp service. It checks the two local HTTP endpoints
before reporting success. No guest, mount, token or policy is modified.
If interrupted, inspect the reported backup and service before resuming;
restore the backed-up module with the WebApp stopped if rollback is required.

In Traefik Manager, configure each existing HTTP service's native health check
with path `/api/v1/health`, method GET and expected status 200. For example,
use a 30-second interval and a 10-second timeout. Configure the check on port
8081 only after deploying the new module. No public router exception is required:
Traefik probes the backend address directly. Keep guest and enrollment routers
restricted to their existing API paths.

If both health endpoints intermittently time out, test the same paths
directly on the CT and through the proxy. A fast TCP handshake but slow
HTTP response can indicate application or resource contention. Inspect
the CT's cgroup CPU, memory and I/O pressure (including ancestor limits);
zero OOM kills does not rule out memory reclaim stalls. A running
64 MiB CT showed severe memory and I/O pressure that dropped after
raising its RAM to 256 MiB. On an existing CT with sufficient host
headroom, increase memory using `pct set CTID --memory 256` and verify
the effective limit and both health endpoints. The installer default
only affects new CTs. Keep TLS validation, authentication, rate limits
and the machine/browser route separation intact.


### Local CIFS permission compatibility repair

Existing node-local share registrations may contain optional `FILE_MODE`
and `DIR_MODE` keys. Both accept three octal permission digits or a leading
zero followed by three octal digits; special permission bits, invalid octal
values and additional mount options are rejected. Absent keys default to
`0666` for files and `0777` for directories. Registration with
`pveshare shares ... --file-mode 0766 --dir-mode 0777` persists the values.
An explicit registration overwrite preserves existing modes unless replaced
by those options. Modes are node-local, not NAS ACLs or new cluster catalog
fields. The WebUI does not yet edit them. Already mounted shares are not
remounted; the selected modes take effect at the next normal mount.

On an existing standalone node after the guest identity upgrade:

```bash
git pull --ff-only
bash deploy/update-share-modes.sh
```

Pause management and native guest/mount operations. This targeted update
replaces the CLI and its paired guarded-operation checksum, with a private
backup, and restarts only node management services. No guest or existing
mount changes. Verify `pveshare --json status` and refresh the WebUI before
retrying a blocked startup action. An incomplete inventory for any other
reason still blocks guarded operations. Cluster operators use the existing
coordinated node-only upgrade on all participating nodes while ingress and
native operations are paused; do not run the standalone updater on a cluster.


### Guest-agent dialog transient gateway error handling

After the machine health check upgrade, install the browser-only repair:

```bash
git pull --ff-only
bash deploy/update-agent-dialog.sh CTID
```

The updater replaces the browser script and restarts only the WebApp, then
verifies both local liveness endpoints. Reload the browser. Agent inspection
may retry once on temporary HTTP 429/502/503/504 or a network failure; policy
changes, enrollment, rotation, revocation and queued writes are not replayed
automatically. Save remains unavailable until an inspection verifies the
current enrollment and attachment identity. A failed write requires inspection
of current state before retrying. This improves recovery and error reporting,
but does not fix actual Traefik network or upstream availability failures.

### Guest read queue and separate read-only broker

For an existing **paired HTTPS guest-identity deployment at 405883e**, apply
the coordinated upgrade rather than an older component-only updater:

```bash
git pull --ff-only
bash deploy/update-guest-read-queue.sh CTID
```

On clustered deployments, pause native operations, stop the WebApp, run
`bash deploy/update-guest-read-queue.sh --node-only` on **every** participating
node, then `bash deploy/update-guest-read-queue.sh --web-only CTID` on the
WebApp host. Do not mix old and new reader versions. Fresh installs include
the new socket. Historical component upgrades should use their original
pinned release, not this newer tree.

The upgrade backs up modified code and the existing agent archive, restarts
only management listeners, installs and enables
`pveshare-guest-reader.socket`, and publishes the updated agent bundle.
It does not rotate tokens, change policy, restart guests, remount shares,
change credentials or replay the durable operation queue. Both local
liveness endpoints are checked; they do not prove guest synchronization.

The WebApp uses a small, in-memory FIFO exclusively for authenticated guest
reads: two concurrent jobs, eight queued jobs, two seconds maximum queue
wait. Expired jobs are discarded; no stale snapshot or mutation is replayed.
Guest configuration is single-flight per token and a successful pull starts
the five-second cooldown. Temporary failures return 429/503 and Retry-After.
Node enrollment has separate admission capacity. The paired node's
`/api/v1/guest-read` endpoint uses a distinct, peer-credential-checked root
socket (two concurrent requests), with only identity, catalog, and device
configuration commands; the write socket continues to serialize mutations.
Policy editing uses catalog-only reads and does not require a running VM.
Native directory mappings are collected in one call, and unverified
mappings are waiting, not detached. No old HTTP guest-reader fallback.

Existing installed guest agents remain protocol-compatible; to receive
retry and current-status improvements, reinstall the new verified bundle
using the existing guest token and unchanged local settings, or use the
guest-side update procedure in [guest-agent/README.md](../guest-agent/README.md).
No token rotation is necessary. Check:

```bash
systemctl status pveshare-guest-reader.socket --no-pager
```

Inside the guest, check `sudo /usr/local/sbin/pveshare-guest-agent status`,
`findmnt -t virtiofs` and the synchronization journal. A real Traefik 502
still needs proxy/upstream log correlation; the queue does not fix unrelated
network or proxy failures. Rollback requires restoring both node and WebApp
code from the printed backups while management is paused; disable the new
socket only if it was not present previously. Keep guest code and tokens
unchanged during rollback (the guest API schema is compatible).

### Share permissions and safe mount locations

After the guest read queue upgrade (61456be), apply the coordinated permission
upgrade on the Proxmox host:

```bash
git pull --ff-only
bash deploy/update-share-permissions.sh CTID
```

For a cluster, stop the WebApp first, pause native operations, use
`--node-only` on every participating node and finish with `--web-only CTID`.
Do not save new mode fields until every node is upgraded. Older readers
reject definitions containing the new fields. The updater backs up only code,
requires an idle operation queue and restarts management services; it does not
change share definitions, permissions of existing files, native guest devices
or current mounts.
The exact earlier local three-mode `share_apply.py` variant is accepted and
backed up; other unrecognized local changes still stop the upgrade. The
per-mount override is superseded by persisted catalog modes.

In the WebApp, create a share with file and directory modes, or open Edit
share and Save permissions. Values must be four-digit octal (0000–0777);
setuid/setgid/sticky bits and arbitrary mount options are rejected. Existing
share definitions without explicit modes retain local registration values
(including customized modes). The edit dialog shows those inherited values
as unset, not as guessed defaults. Explicit modes apply on the next host
CIFS mount on assigned nodes, including startup. No forced remount or chmod
is performed. CIFS client presentation is not a substitute for NAS ACLs;
all attachments sharing a host mount share its presentation. New mounts
also use nosuid,nodev.

Host mounts are restricted to descendants of /mnt/nas. The unmounted
directory must be empty, root-owned and not writable by non-root users,
with safe, non-symlink ancestors and no overlapping mount. New guest
targets are restricted to descendants of /mnt; an empty VM path retains
the existing generated /mnt/share-ID default. Existing unsafe attachment
records remain visible for cleanup but cannot be newly attached or enabled.
The Linux guest agent still enforces its configured mount root, safe
ancestors and empty directories. Native LXC mount validation remains
Proxmox's responsibility; a root administrator can independently change
native configuration outside this application.

Rollback before saving new mode fields by restoring the printed code
backups. Once explicit fields are saved, older code cannot read them;
do not downgrade without a separately reviewed catalog migration.


### Guest synchronization independent of dashboard refresh

After completing the share-permissions update, run the WebApp-only update on
the host of the existing WebApp CT (standalone or clustered):

```bash
git pull --ff-only
bash deploy/update-guest-cluster-sync.sh CTID
```

Pause browser and enrollment requests during the restart. The updater verifies
the manifest and installed module hashes, retains a private backup, syntax-checks
the new modules and verifies both health endpoints. It does not change the node
runtime, guest agent, guest identity, tokens, preferences, native mounts or
desired catalog. A failed or interrupted update needs operator inspection of the
backup and staged files; do not resume mixed modules.

Guest configuration is read from the current owner's native view of
`/etc/pve/share-manager/shares/` and `/etc/pve/share-manager/attachment-definitions/`.
In clustered mode the pinned anchor resolves ownership; the current owner checks
quorum, guest instance and desired-state revisions, including current placement
and device evidence. The guest read queue uses enrolled TLS identities independent
of browser dashboard refresh, while the browser write gate retains its freshness
requirements. No new background poller or cached desired-state replica is added.

Offline regression includes enrollment, rotation, revocation, admin sessions,
TLS routing and simulated owner migration against shared desired records. For a
live multi-node acceptance test, use a disposable guest, close the dashboard
for more than 90 seconds, verify a token-scoped agent pull on a secondary node,
then verify a reviewed safe migration and subsequent pulls from the new owner.
Test quorum loss only in a disposable cluster: requests must fail closed and
the guest must preserve existing mounts. Actual multi-node and HA acceptance
remain experimental until validated on Proxmox.
