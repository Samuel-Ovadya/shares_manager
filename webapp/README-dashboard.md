# Base WebApp dashboard

Native Node.js and static HTML/CSS/JavaScript, no npm dependencies, database, login or sessions. Traefik/operator handles browser ingress and access control. Restrict port 8080 to trusted ingress; direct access bypasses any reverse proxy authentication. No writes or generic commands. The existing internal node transport is unchanged and no PKI setup is included.

## Install
Run from the extracted bundle on PVE as interactive root:
    bash install-dashboard.sh CTID
Only the installer-tagged Alpine CT is changed; the script starts and enables its OpenRC service. Use loopback for local checks, or all interfaces with restricted ingress for Traefik. The UI is usable as a shell immediately. Without a configured and available node API, it explicitly reports no live source; it does not show fixture inventory. Existing node source settings can be supplied separately as root-owned /etc/pveshare-web/nodes.json and existing client TLS files under /etc/pveshare-web/tls/ as documented in the client pilot; no certificate issuance or permanent host API installation is performed here.

## Service commands (on PVE)
    pct exec CTID -- rc-service pveshare-web status
    pct exec CTID -- rc-service pveshare-web restart
    pct exec CTID -- rc-service pveshare-web stop

## Tests
    node --test node-client.test.mjs server.test.mjs
The HTTP application tests check real loopback HTTP responses, unconfigured state, request scope, redacted browser projection and explicit errors. The browser requests base observations while visible (30s after previous completion), manual refresh and explicit connectivity checks. Hidden tabs stop recurring requests. No health/static probe. Browser access is unauthenticated by design, not a security boundary. Actual Alpine OpenRC deployment remains to be tested.
