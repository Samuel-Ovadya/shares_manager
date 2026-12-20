# Host-local credential provisioning and replacement (standalone)

The global definition contains an opaque credential_ref, never a username,
password, credential path supplied by a client, or secret digest. A verified
standalone root operator can explicitly bind a legacy credential to that
reference or provision a new credential before local registration.

Existing CLI credential location is preserved:
`/etc/share_manager/credentials/<share_id>` (root-owned 0600).
The new root-only directory `/etc/share_manager/credential-bindings/` mode
0700 contains a private 0600 non-secret JSON binding per share ID. The binding
identifies the local node, share ID, credential reference, immutable endpoint
and mount path, and file stat identity (device, inode, size, mtime, ctime).
No password hash is stored. This detects ordinary replacement or modification
of a local file but is not cryptographic integrity against root or offline
disk manipulation. Files/metadata remain outside pmxcfs.

Commands run as root alongside the current watcher/config manager:

    python3 -B credential_guard.py status SHARE_ID
    python3 -B credential_guard.py adopt SHARE_ID
    python3 -B credential_guard.py provision SHARE_ID
    python3 -B credential_guard.py update SHARE_ID --expected-token TOKEN

Adoption verifies a matching local registration and the existing credential's
root ownership, exact private permissions, regular non-linked file, bounded
size and supported username/password format. It does not rewrite the file,
restart services, mount, unmount, or authenticate to the NAS. Adoption is
idempotent if the existing binding still matches.

Provision prompts interactively for username and hidden password, verifies
the global assignment and complete local inventory proving registration
absence, then creates the existing CLI credential path and binding using
atomic no-clobber publication and local fsync. It intentionally does not
create local share registration or start services. The legacy CLI rejects
a pre-existing credential when registering a new share; a dedicated guarded
registration action must consume the provisioned credential in a later
milestone. A newly initialized node must have the CLI inventory directory
available before absence can be established.

The guard holds global-config, registration and attachment locks for
adoption, provisioning and replacement. Existing files or stale bindings
are not silently overwritten. Changed credentials, copied bindings, and
file metadata changes invalidate readiness; policy revision alone does not.
No secret or secret-derived digest is exported. NAS password rotation,
account administration, and share ACLs are outside Share Manager scope.

## Explicit replacement

The root-only status command supplies an opaque non-secret update_token
derived solely from file stat metadata and binding identity; null means
replacement is blocked. An existing matching immutable binding and
verified local registration are required. Adopt an existing legacy file
first. A previously bound file that is missing or changed can be repaired
explicitly if its binding still matches and any existing file is safe.
Unsafe paths and identity conflicts are blocked.

The update command requires the current token, prompts for replacement
credentials, and verifies the token again under the infrastructure locks.
Each file replacement uses an atomic local rename and fsync; if interrupted
between the credential and binding writes, readiness becomes unverified.
A fresh explicit update can recover this condition. No persistent secret
backup is made. A successful update changes only the credential file and
its private binding; the legacy local registration USERNAME field remains
unchanged and is not used for CIFS authentication. The credential file is
authoritative. Replacement does not change the NAS account, global catalog,
local registration, mount, guest attachment, or service policy. An existing
SMB session may continue using its existing authentication until reconnect;
successful storage is not proof the NAS accepts the new credentials.

The optional --stdin accepts the same bounded two-line credential format
(username= followed by password=, each newline-terminated).
It is intended for a future authenticated host broker using a private pipe;
it is not an HTTP API. Never put passwords in arguments, environment,
shell history, queue requests, pmxcfs, browser storage or logs.

## Mount failure and WebUI contract

The CLI's explicit single-share JSON mount returns result_code
access-denied only on the C-locale CIFS helper permission-denied diagnostic,
credential-missing for a missing credential file, and mount-failed for an
unclassified CIFS helper failure. These codes are operational observations,
not continuous authentication health. Access denial can be caused by
invalid credentials OR NAS permissions. Other errors and TCP reachability
must not be treated as credential rejection. Arbitrary helper output is
not forwarded. Bulk mounts do not attribute a failure to a single share.

When the future WebUI receives a fresh failed mount result for a specific
node and share, show “SMB access denied — check credentials or NAS share
permissions” and offer Update credentials for that node. For missing
credentials offer provision or replacement as appropriate. Do not offer
password replacement as the default remedy for generic or network errors.
A user explicitly submits replacement values through an authenticated,
authorized, encrypted host broker, using the current update token. The
broker invokes the fixed root-side guard with a private stdin pipe; it
must never expose unrestricted shell execution. The queue carries only
non-secret operation identifiers, target identity and outcome; it must
not carry replacement credentials. Keep the updated status distinct from
authentication verified, and offer an explicit retry mount, not a force
remount or automatic retry. Future multi-node updates must independently
authorize each destination and report per-node outcomes.

The WebUI, host broker, and queued mount executor are not implemented in
this slice. Existing background service failures are not automatically
classified by the watcher; no claim of continuous credential testing is
made.

Watcher status for assigned shares in standalone mode:
- missing: credential file/path absent
- unverified: private credential exists but matching binding not established
- invalid: unsafe permissions, path type, malformed binding or unreadable file
- provisioned: file metadata matches explicit local binding

Other deployments/assignments retain unknown. Credentials are not opened for
content during periodic watcher polls; only metadata and the private
non-secret binding are inspected. Provisioned is not proof that the NAS
currently accepts the credentials. The startup-only executor is unchanged;
later registration and guarded mount operations must independently
revalidate readiness within their protected scopes. No new daemon,
database, secret transport to the web LXC, or cluster writes are enabled.

27 isolated credential tests passed, 229 Python tests total; 88 CLI checks passed. Live adoption,
replacement, and NAS failure classification still require node testing.
