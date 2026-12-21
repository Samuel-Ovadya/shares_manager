# WebApp writes — standalone first slice

The read-only WebApp is separate from mutations. Browser access is controlled by the administrator's Traefik ingress; no in-app accounts, sessions or PKI. The approved private HTTP read path remains unchanged. A future explicitly enabled write path uses the same configured node/peer and a separate root socket broker; a source-IP check is not cryptographic authentication. Before enabling writes, restrict the WebApp ingress and node link to the administrator and trusted backend, enforce same-origin browser requests and explicit confirmation, and fail closed outside standalone mode. No plaintext SMB credentials on the HTTP link. Nodes are configured through the trusted backend allowlist, not arbitrary URLs from a browser.

## First implementation
- Add a share definition: validated SMB name/server, new opaque ID, default canonical /mnt/nas path, selected local node, default on-demand policy. Publish with the existing create-only catalog writer. Does not provision, register, mount or enable a service.
- Change desired per-node mount policy: existing catalog revision must match. Change metadata only; actual startup status remains CLI evidence.
- Register, mount, unmount: prepare a single-share queue request from current catalog revision, display it and explicitly approve its digest, enqueue, then read the durable operation state. The worker, not HTTP or the browser, performs the existing guarded action and verifies its result. A queued state is not a mounted state.
- Enable/disable startup: change desired policy, prepare and submit reconcile-preview, wait for successful plan, prepare reconcile-apply with a fresh guarded startup snapshot, show the effect and explicitly approve. Existing mounted/identity/other-drift restrictions apply. No mount/unmount side effect from startup-only reconciliation.
- List recent operations and get an operation by ID. Terminal failures and uncertain results require review, never automatic replay.

The adapter checks exact allowed commands, fields, node identity, share scope, expected revision and explicit digest. Root IPC uses SO_PEERCRED, bounded JSON with duplicate-key rejection and a deadline. It reuses existing root-only config and queue locks. The immutable queue actor remains local-root, identifying the root broker execution context, not a per-person identity; external reverse-proxy logs are separate. A digest binds request content, not authentication. No generic argv, shell, credential parameters, arbitrary paths, share deletion, attachment actions or cluster writes.

## Implementation and validation status
v2/web_write_broker.py implements the local command adapter; v2/test_web_write_broker.py tests metadata-only creation/policy, forbidden credential/path/other-node inputs, prepare versus enqueue, revision and digest rejection, forbidden actions, startup preparation, real temporary queue storage/dedup and socket peer/JSON checks. The private node API now supports an opt-in POST /api/v1/write route (--enable-writes, off by default) to a separate local socket with one in-flight request, bounded JSON and deadlines. The new socket/service templates are not enabled or installed. Browser-facing forwarding and UI are not implemented yet. No real PVE write has been tested.

Run from a reviewed checkout:
    cd v2
    python3 -B -m unittest -v test_web_write_http test_web_write_broker test_operation_queue test_node_api_http test_node_api

57 targeted tests passed (including existing tests). Next: wire the browser-facing backend route and deployment of the separately enabled socket, add browser-side controls with explicit confirmation and verified-refresh/result display, then provide a disposable live validation with an already provisioned test share. Credential provisioning remains host-local through credential_guard.py until a confidential alternative is approved. Attachment lifecycle and multi-node writes follow separate validation. Never block guest startup/migration or initiate background repairs.
