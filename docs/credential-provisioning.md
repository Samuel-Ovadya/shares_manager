# Host-local credential provisioning (standalone)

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
adoption/provisioning. Existing files or stale bindings are not silently
overwritten. If a crash leaves only the credential file, the status is
unverified; explicit operator recovery is required. Rotation, rebind/revoke,
and deletion are separate future workflows. Changed credentials, copied
bindings, and file metadata changes invalidate readiness; policy revision
alone does not. No secret or secret-derived digest is exported.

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

18 isolated tests passed plus 202 previous Python tests (220 total).
84 CLI checks passed in the unchanged preceding CLI revision. Live adoption
and new credential provisioning are pending.
