# Fresh standalone deployment (development branch)

Run from a complete reviewed repository checkout; do not mix the earlier HTTP pilot bundle with this version.

Prerequisites: Proxmox root shell, writable standalone pmxcfs, distro-provided Python Uvicorn/h11, CIFS utilities, trusted node and CT networks. Review package security status and install missing packages separately. Existing firewall rules must permit only the WebApp CT to reach node TCP 9080; the direct WebApp port 8080 must be restricted to the node (enrollment) and trusted Traefik/admin ingress. No app credentials or certificate infrastructure.

1. Run `bash deploy/cleanup.sh` for inventory on the old node; review the output. Decommission real registered shares and guest attachments through the CLI first if you intend to remove them. The cleanup refuses active mounts, registered shares, attachment records, pending or uncertain queue records, and cluster mode. `bash deploy/cleanup.sh --apply` requests confirmation and saves a root-only tar backup before removing the listed project paths. It leaves guest deletion, older pilot evidence and unknown paths to explicit administrator review.
2. Run `bash deploy/install.sh` from the reviewed checkout on the clean node. It can bootstrap a new Alpine CT or use a verified empty bootstrap CT. Enter management IPs, the browser origin used by Traefik, and either the direct CT URL for watcher enrollment or manual enrollment. The first automatically registered node becomes the anchor. The installer starts the on-demand API/socket brokers and queue worker, not the legacy periodic observer. It initializes empty shared catalogs and refuses preexisting project paths.
3. Installer runs a read-only HTTP smoke test, including the root catalog broker. Run `bash deploy/smoke.sh CTID NODE ORIGIN --write` for the explicit metadata write + queue test. This creates a uniquely named disposable catalog record (no NAS credentials, registration or mount) and checks revision update, explicit preview enqueue and terminal worker result. The records remain for later inspection/cleanup.

For the real lifecycle smoke, use an empty disposable NAS share and a stopped, dedicated guest with the exact Proxmox tag `pveshare-e2e`. Run:

    bash deploy/lifecycle-smoke.sh CTID NODE ORIGIN NAS_SERVER NAS_SHARE lxc GUEST_ID

Use `vm` instead of `lxc` for a disposable VM. The script asks for explicit confirmation and credentials on the host, then uses the HTTP queue for register, mount, share startup enable, guest attachment register/attach/startup enable/disable/detach/remove, share startup disable, unmount and local registration removal. It does not start the guest or write NAS files. It retains the desired share and operation evidence, and stops for inspection on any failed/uncertain operation. Run separately for each guest type.

Only standalone mode is enabled by the installer. Actual share mount, startup actions, and guest attachment lifecycle require that live test. The cluster metadata and preview queue have a native lock adapter behind explicit gates; cluster effect execution is still gated; no multi-node/HA or real Proxmox execution is asserted by local tests. Installation failures leave identifiable resources for inspection; no automatic destructive rollback. Do not treat the scripts as a validated production release before running the live smoke.

The manifest covers the deployment payload and scripts; obtain the checkout from a trusted pinned commit. The manifest is an integrity check, not a signature.

### Cluster installation (experimental, not live-validated)

Use `bash deploy/install.sh --clustered` on the first clean, quorate node; it creates the WebApp and shared catalog. For each additional clean host, add its management IP as an exact /32 to the WebApp registration allowlist and restart the WebApp, then run `bash deploy/install.sh --clustered-node` on that host. Enter the existing WebApp CT's direct private IP/URL; do not create another CT. The node-only path preserves the shared catalog. With manual enrollment, add each endpoint to the WebApp configuration instead. All nodes must use the same version. Provision SMB credentials locally using `python3 -B /opt/pveshare-api/credential_guard.py provision SHARE_ID --clustered` per assigned node. Read [cluster-write-progress](../docs/cluster-write-progress.md) for operator review and limitations. Do not use standalone cleanup on a cluster.
