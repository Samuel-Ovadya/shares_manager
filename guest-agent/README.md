# Optional Linux VM guest agent

A root-operated Python standard-library one-shot reconciler, invoked by a systemd
timer approximately every minute (with jitter). It does not open a listening port,
run remotely supplied commands, hold SMB credentials, install guest startup
dependencies or control VM power. Tested logic is isolated; live PVE behavior
must be validated by the operator.

## Install

First enable the separate guest API using the [deployment guide](../deploy/README.md#optional-linux-vm-guest-agent).
Use the Guest agent button on a VM's attachment to enroll the VM and copy its
bearer token. The token is persistent, shown once, and can be rotated/revoked.
Set each required attachment's agent policy to Automatic; default is Manual.
Copy the generated **Install command** from the enrollment dialog and run it
inside the VM. No repository checkout is required. It downloads the installer,
agent, service, timer and uninstall script from the configured HTTPS agent
endpoint using the token entered interactively (no token in command arguments),
verifies the SHA-256 supplied by the management UI, extracts into
a private temporary directory, installs and enables the systemd units, then
removes the temporary files. This path requires curl, tar, sha256sum, sudo
(or run the inner command as root), Python 3 and systemd. Do not bypass TLS or
checksum checks. The installer asks once for comma-separated existing local
non-root desktop users, suggesting the sudo caller, or `none` for a headless
VM. The choice is local, not supplied by the WebApp. Alternatively append
the mount root and explicit user list (e.g. `/mnt alice,bob` or `/mnt none`).
Without a controlling terminal, supply the user list explicitly.

Alternatively, from a reviewed repository checkout inside the VM:

```bash
sudo bash guest-agent/install.sh https://agent.example.internal 102
# Optional explicit local mount root and existing desktop users:
sudo bash guest-agent/install.sh https://agent.example.internal 102 /mnt alice,bob
```

Paste the token at the interactive prompt; never put it in a command argument
or URL. The HTTPS certificate must be trusted by the VM. Do not disable
certificate validation. Linux with Python 3, systemd and VirtIO-FS support is
required. The service creates only root-owned empty directories beneath the
locally allowed /mnt subtree (default /mnt), with mode 0711 (traversal but
not listing for other users), despite the private service umask. Existing
directories are never chmodded automatically; if an old installed agent
created a restrictive parent, inspect with `namei -l` and correct just that
local, unmounted parent as an administrator (e.g. `sudo chmod 0711 /mnt/nas`
if that is the intended policy). Never chmod a mounted NAS tree to fix
traversal. The agent refuses symlinks, writable parents,
overlapping targets, existing foreign mounts and nested mounts. Configured guest
paths outside that tree require manual setup. Empty paths use /mnt/share-ID.

The guest agent requests current desired attachments, without receiving NAS
addresses/credentials or other VMs' data. A native device not yet applied,
a mismatched mapping, or an unverified host SMB mount is reported as waiting.
The agent uses fixed mount/umount argv, not the shell. If a matching mount already
exists but was not created by the agent, it is reported without taking ownership.
A changed read-only setting on a mounted device reports conflict rather than
remounting behind the user's back; it is a guest-side preference, not a
security boundary against guest root. Desktop shortcut creation runs as each
locally specified desktop user, never as root inside that user's home, and
does not replace or remove existing shortcuts. Legacy single-user config is
accepted by the new agent; newly installed config stores a list in
`desktop_users`. Missing/deleted users are skipped without blocking sync. If xdg-user-dir is absent or the
desktop path is unsuitable, the shortcut is skipped.

## Operations

```bash
systemctl status pveshare-guest-agent.timer
sudo systemctl start pveshare-guest-agent.service
sudo /usr/local/sbin/pveshare-guest-agent status
sudo journalctl -u pveshare-guest-agent.service -n 50 --no-pager
findmnt -t virtiofs
```

Automatic mounts verified ready devices; Manual preserves existing mounts;
Disabled requests normal unmount of agent-owned mounts. When an authoritative
configuration no longer includes an attachment or explicitly requests detachment,
the agent attempts a normal unmount of its own matching mount ID/tag/path/boot
record. Busy or conflicting mounts are never force/lazy unmounted. API errors,
revoked tokens, unavailable PVE evidence, invalid snapshots and pending devices
do not cause destructive reconciliation. After reboot, old mount ownership is
discarded. If the agent was interrupted between mounting and saving ownership,
a matching preexisting mount is not adopted and requires manual review.
The agent never makes boot depend on a mount. Native Proxmox behavior itself
may still fail or hang when backing resources disappear.

Local configuration/token reside root-only under /etc/pveshare-guest-agent.
Ownership and last self-reported status are under /var/lib/pveshare-guest-agent.
Changing VM identity or endpoint while retained ownership exists requires
explicit local review; it won't apply another VM's configuration to old mounts.
Status reports are advisory and not trusted host evidence. Status/shortcut
creation does not prove NAS data availability.

## Manual validation on a disposable VM

1. Enroll and set one attachment Automatic; install with TLS validation.
2. Run sync and check findmnt, then repeat; confirm no stacked mount.
3. Disable the attachment's agent policy and verify normal unmount; repeat
   with an application using the share and verify busy is reported.
4. Stage a VM attachment; confirm waiting until a full stop/start.
5. Interrupt HTTPS access; confirm existing mounts remain.
6. Rotate/revoke token; verify old agent cannot access config, mounts remain.
7. Create a conflicting mount manually; confirm agent refuses to change it.
8. Check a second VM's token cannot retrieve the first one's config; ensure
   the agent listener answers 404 for administrative endpoints.
9. Test a desktop user with xdg-user-dir and verify the symlink.

No live VM operations are run by the repository tests.

## Uninstall

```bash
sudo bash guest-agent/uninstall.sh
```

Stops/disables the service, removes program, units, config and token, but
preserves mounted filesystems and ownership history. If desired, first disable
the policies and let normal unmount finish; revoke the token in the WebApp
afterwards. Review any retained state before reinstalling for a different VM.

### Upgrade an installed agent without changing its token

The new authenticated archive is advertised via the existing WebApp dialog.
Reinstall with the existing token, unchanged mount root and desktop users, or
copy the reviewed `guest-agent/agent.py` from the updated trusted checkout to
the VM and compare its SHA-256 with the repository deployment manifest.
After confirming no synchronization is active, install the reviewed file:

```bash
sudo systemctl stop pveshare-guest-agent.timer
if sudo systemctl is-active --quiet pveshare-guest-agent.service; then
  echo 'Synchronization in progress; wait for it to finish before updating.'
  sudo systemctl start pveshare-guest-agent.timer
else
  sudo install -o root -g root -m 0755 guest-agent/agent.py /usr/local/sbin/pveshare-guest-agent
  sudo systemctl start pveshare-guest-agent.timer
fi
```

The executable-only update preserves config, token, ownership, and existing
mounts. Sync after updating if needed. Status now observes the kernel mount
table and labels the previous report separately; legacy reports without a
path cannot prove a current matching mount. A failed configuration request
does not authorize any destructive action. The client retries one transient
429/502/503/504 or transport error with bounded backoff; invalid response
data and rejected authentication are not retried.
