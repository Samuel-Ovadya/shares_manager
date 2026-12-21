# Standalone WebApp backend client pilot

This is the read-only integration slice following the WebApp LXC bootstrap. No permanent deployment. No browser listener, writes, guest hooks, HA, SSH or periodic observer migration.

## Design

The WebApp service account makes HTTPS GET requests to an administrator-controlled node allowlist. TLS validates the server SAN and dedicated CA and authenticates the client with the separate client CA. Response identity and probe scope are checked. One explicit anchor supplies membership context; it does not authorize endpoints. Fanout is limited to two simultaneous nodes by default, eight configured nodes and a 4 MiB response cap per request to bound memory in a small CT. A larger response fails closed; tune only after measuring resource use. Same-kind in-flight collection is coalesced; concurrent different-kind requests return busy; no caching or background timer. Each request has an 85-second overall deadline; multiple fanout waves can take longer. Missing, unavailable, stale or catalog-inconsistent evidence is not current. The backend keeps raw authenticated observer evidence internal: a browser-facing response allowlist and user authentication remain future work.

## Live pilot

Copy this directory to the Proxmox host using your normal administrative mechanism. Review the script and verify the bundle integrity independently before execution. Run as interactive root on the same standalone host as the bootstrapped container:

    bash live-cross-ct.sh <CTID> <PVE-management-IPv4>

Choose the actual local Proxmox management IP (not the CT IP). Port TCP 9443 must be free and existing firewall policy must permit the CT and restrict other remote sources before starting. The script does not add firewall rules or alter interfaces, DNS or DNSMasq. It will ask for TEST before deploying the disposable API; decline if the network prerequisite is not met. Existing distro Uvicorn/h11 from the previous pilot and matching trusted CLI/observer baseline are mandatory. No packages installed. No concurrent admin, guest or queue changes during the pilot.

The script retains validated staging and preservation logic from the prior loopback pilot. It uses SHA-256 pinned API sources, separate ephemeral CAs, the existing root-only broker, a temporary management-address service, and temporary restricted CT client files. It verifies authenticated health, one base and one extended observation from the actual service user, and rejection of a wrong node identity. Existing guest configs, catalogs, matching mount IDs and watcher/worker invocation identities are compared before/after. Cleanup stops only the new API/socket, deletes its staged files and temporary CT files, and retains root-only host evidence. If cleanup reports failure, inspect before rerunning.

## Development validation

Run: node --test node-client.test.mjs

Six tests passed using Node.js v24.24.0: configuration, response constraints, bounded/coalesced collection, partial failure, roster/catalog coherence, and a real loopback HTTPS/mTLS server with certificate rejection, busy response, byte cap and deadline. Bash syntax and Node syntax checked. No Proxmox cross-CT pilot run in development; real firewall, connectivity and cleanup remain unverified. This pilot is not a permanent deployment; a production certificate lifecycle and API deployment plan remain pending.
