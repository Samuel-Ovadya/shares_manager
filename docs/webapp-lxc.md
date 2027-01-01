# WebApp LXC bootstrap — 2026-12-21

> Historical bootstrap design; the current secure installation is documented in [deploy/README.md](../deploy/README.md). The TLS/mTLS details below describe the earlier pilot, not the current paired HTTPS installer.

## Scope and design

The next integration boundary is a native unprivileged Alpine LXC on an administrator-selected Proxmox node. The WebApp backend will run as a dedicated ordinary user and contact each node's read-only HTTPS/mTLS API; the browser will talk to the backend, not directly to nodes. No SSH, host Node.js, Docker, extra database or host filesystem passthrough. The independent queue worker and existing watcher remain untouched. No guest startup or migration gate is introduced.

This slice creates only the runtime foundation, not the application, certificates, node API deployment, or HA resource. The CT stays running after successful bootstrap but starts neither automatically at boot nor through HA. Later HA eligibility requires shared or replicated storage and explicit administrator configuration; do not assume it from this test.

| Setting | Value |
|---|---|
| Hostname | pveshare-web |
| Container | Alpine, unprivileged, no nested-container features |
| CPU/RAM/swap/disk | 1 core / 64 MiB / 0 / 2 GiB by default; 256 MiB temporary bootstrap RAM |
| Network | Existing Linux management bridge, explicitly chosen IPv4 DHCP or static CIDR and gateway |
| Runtime | Stable Alpine signed distribution Node.js package (minimum 22) and CA certificates; upgrade fresh CT packages |
| Identity | pveshare-web, non-root, nologin |
| Application code | /opt/pveshare-web, root-owned 0755 |
| Future configuration/credentials | /etc/pveshare-web, root-owned, service group readable/traversable 0750; private keys provisioned separately with restricted permissions |
| Private local runtime data | /var/lib/pveshare-web, service-owned 0700 |

No host network, DNS resolver, DNSMasq, existing service, existing guest, mount, share catalog or queue modification is part of this installer. DHCP, if selected, uses the existing network. Internet and working DNS inside the new CT are required for packages. Use a trusted, supported Alpine template and review package/security support before deployment; a Node major-version check is not a security audit.

## Install and live validation in one step

On the target PVE host, download and verify the pinned installer from the corresponding commit, then run as root:

```bash
bash install-webapp-lxc.sh
```

The script lists active storage options, installed/official available Alpine templates and existing bridges; choose a free CTID and unused network address. It asks for CREATE before downloading any absent template or creating the CT. If the official list is empty or stale, stop and review the Proxmox template catalog; the script does not refresh it automatically. Choose a maintained release with Node.js 22 or newer (e.g. Alpine 3.22 or newer where supported). Local existing templates must be trusted by the administrator.

After native pct creation, it starts only the new CT, upgrades and installs packages inside it, then verifies CT configuration and actual user namespace, Node execution as the non-root account, CA bundle, no SSH server package, directory ownership/modes and unchanged hashes of other guest configurations. No web listener is deployed. The script leaves the new CT running. It does not automatically delete a partial installation or overwrite an existing CT; inspect the reported CTID after any error, and select a new free CTID if retrying from scratch.

Repeat the non-mutating component check on an already running installer-tagged container:

```bash
bash install-webapp-lxc.sh --verify CTID
```

The repeat check does not start a stopped container, install packages or snapshot existing guests. Run without concurrent administrative changes. The initial test compares existing configuration contents, not every aspect of existing guest runtime or network behavior.

## Evidence and handoff

- Code: [webapp/install-webapp-lxc.sh](../webapp/install-webapp-lxc.sh).
- Local validation: Bash syntax, both embedded POSIX shell syntax checks, help path, non-root refusal. No real PVE/Alpine runtime available in the development workspace.
- Live standalone validation: administrator-reported PASS on 2026-12-21. Alpine 3.24.4, Node.js 24.24.0, dedicated non-root UID, signed packages, no SSH and existing guest configuration hashes unchanged. CT remains running; no application deployed. Thin-pool capacity warning remains an administrative storage issue. No multi-node or HA guarantee.
- Next: implement the dependency-light backend mTLS client and demand-triggered bounded aggregation with real cross-CT live validation. The deployed production node API still needs deliberate management-network binding and certificate provisioning; no SSH and no observer migration until validated.

References: [Proxmox pct](https://pve.proxmox.com/pve-docs/pct.1.html), [Proxmox pveam](https://pve.proxmox.com/pve-docs/pveam.1.html), [Alpine packages](https://pkgs.alpinelinux.org/packages?name=nodejs), [Alpine release support](https://alpinelinux.org/releases/).
