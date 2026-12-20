# CLI reference

Use `v2/pve_share_manager.sh` on the intended PVE node as root. Examples below use the command name `pve_share_manager.sh` installed in PATH; if you keep the script in your current directory, use `./pve_share_manager.sh` instead. See [operations](operations.md) before modifying live resources. Examples use illustrative names and IDs; replace them with your own.

## Inventory (read-only)

| Command | Purpose |
|---|---|
| `pve_share_manager.sh` | Interactive menu (requires terminal; can perform mutations) |
| `pve_share_manager.sh --help` | Command help |
| `pve_share_manager.sh list` | Human-readable registered host shares |
| `pve_share_manager.sh --json list [--check-connectivity]` | Host share inventory |
| `pve_share_manager.sh attachments` | Human-readable attachment inventory |
| `pve_share_manager.sh --json attachments` | Structured attachment inventory; no VM agent probes |
| `pve_share_manager.sh --json status [--probe-vms] [--check-connectivity]` | Combined host and attachment inventory |

`--json` may be placed before or after the command. `--probe-vms` applies to status only; `--check-connectivity` probes NAS TCP port 445 (one-second socket timeout per server). It is supported by JSON list and status, not attachments. VM inspection requires an opted-in, trusted Linux QEMU guest agent. Read [status contract](status-contract.md) for exact field meanings.

## Host share lifecycle

| Command | Effect |
|---|---|
| `shares --name NAME --dsm-ip HOST --username USER --password-stdin` | Register only and generate a disabled share service |
| `add ...` | Alias for shares |
| `shares --name SHARE --mount` or `mount SHARE` | Mount now; no change to startup policy |
| `mount` | Mount all registered shares; use with care |
| `shares --name SHARE --unmount` or `unmount SHARE` | Unmount now; no change to startup policy |
| `shares --name SHARE --enable` | Enable and start share service, verify mount |
| `shares --name SHARE --disable` | Stop active share service and disable startup |
| `remove SHARE [--yes] [--lazy]` | Stop/disable, unmount, remove local registration, credentials and unit; keep mount directory and NAS data |

SHARE accepts name or UUID. Existing registration is used for state-only operations. `--disable` does not necessarily unmount an independently mounted share if its systemd service is inactive; inspect the runtime state and use `unmount` if required. Removal refuses while any attachment definition references the share, including detached definitions.

### Definition options

| Option | Meaning |
|---|---|
| `--id ID` | Optional control-plane ID (32 lowercase hexadecimal characters); requires complete noninteractive share definition |
| `--name NAME` / `--share NAME` | SMB share name or existing UUID |
| `--dsm-ip HOST` | NAS IP address or hostname |
| `--username USER` | SMB account |
| `--password-stdin` | Read one password line from stdin; never put it in argv |
| `--mount-point PATH` | Absolute local mount path; default `/mnt/nas/NAME-UUID` |
| `--overwrite` | Explicit replacement of existing definition and credentials; review prerequisites and back up first |
| `--mount`, `--unmount` | Runtime action (mutually exclusive with one another) |
| `--enable`, `--disable` | Startup action (mutually exclusive with one another) |

Names allow letters, digits, dot, underscore and hyphen, excluding `.` and `..`. Mount points must be canonical absolute paths, not the root filesystem. When scripting, supply all definition values and the password explicitly; missing values may prompt on an interactive terminal. Duplicate registration is rejected unless overwrite is explicitly requested.

An explicit ID allows registering the same logical share on multiple nodes without changing the existing auto-generated ID default. The ID must match an existing definition's endpoint and share name if used with `--overwrite`; an endpoint already registered under another ID is rejected. No credentials are replicated by this option. JSON results may include a structured `resource` identity.

### Example: register, inspect and mount

Run only against an authorized NAS share:

```bash
read -r -s -p 'SMB password: ' SMB_PASSWORD
printf '\n'
printf '%s\n' "$SMB_PASSWORD" | pve_share_manager.sh --json shares \
  --name media --dsm-ip nas.example.internal --username media-user --password-stdin
unset SMB_PASSWORD

pve_share_manager.sh --json list --check-connectivity
pve_share_manager.sh --json mount media
pve_share_manager.sh --json list
```

Registration without action flags leaves it unmounted and disabled. To change startup policy: `pve_share_manager.sh --json shares --name media --enable`. Do not blindly disable or unmount a share that guests or host workloads are actively using.

## Guest attachment lifecycle

| Command | Effect |
|---|---|
| `attachment --share SHARE --vmid ID --type lxc\|vm --subdir RELATIVE [--guest-path PATH]` | Register only; no native mount/device created |
| `configure-attachment ...` | Alias for attachment |
| `attach ATTACHMENT_ID` | Add mount/device using the verified host share |
| `detach ATTACHMENT_ID` | Remove mount/device while retaining the definition |
| `enable-attachment ATTACHMENT_ID` | Enable startup, start required share service and attach |
| `disable-attachment ATTACHMENT_ID` | Stop attachment service, detach and disable startup |
| `remove-attachment ATTACHMENT_ID` | Disable, detach and remove record/unit |
| `migrate-attachments --apply` | Explicit legacy record conversion; back up before running |

Attachment registration options:

- `--id`: optional cluster-assigned 32 lowercase hexadecimal attachment ID; existing IDs are rejected.

- `--share` (alias `--name`): existing share name or UUID.
- `--vmid`: PVE guest ID on the intended node.
- `--type`: `lxc` or `vm`.
- `--subdir`: existing relative path inside the share; `.` means root. Registration stores root as the empty string. The directory must exist at attach time; it is not created for you.
- `--guest-path`: absolute path, required for LXC, optional for VM runtime inspection. For VMs this is observation metadata, not a guest-side mount command.

### Example: LXC

With a disposable, stopped container (example ID 900) and an already mounted authorized share:

```bash
pve_share_manager.sh --json attachment --share media --vmid 900 \
  --type lxc --subdir . --guest-path /mnt/media
pve_share_manager.sh --json attachments
```

Copy the returned attachment ID, not the share ID, into `ATTACHMENT_ID`:

```bash
pve_share_manager.sh --json attach "$ATTACHMENT_ID"
pct config 900
# Start the test CT only if it is intended to run:
pct start 900
pve_share_manager.sh --json attachments
```

The native config contains an `mpN` entry. Stop the disposable container before detaching for the validated workflow. Live changes to running guests are not guaranteed.

### Example: VM

With a disposable stopped VM (example ID 901):

```bash
pve_share_manager.sh --json attachment --share media --vmid 901 \
  --type vm --subdir . --guest-path /mnt/media
# Set ATTACHMENT_ID to the new returned ID before continuing.
pve_share_manager.sh --json attach "$ATTACHMENT_ID"
qm config 901
pvesh get /cluster/mapping/dir --output-format json
```

The script reports the VirtIO-FS tag. Inside a compatible Linux VM, after the device is available:

```bash
mkdir -p /mnt/media
mount -t virtiofs YOUR_TAG /mnt/media
```

Replace `YOUR_TAG` with the actual printed identifier. On the host, `pve_share_manager.sh --json status --probe-vms` checks the guest mount via a trusted agent. An absent guest mount does not mean the device is unconfigured. Guest persistence (e.g. fstab) is managed separately by the guest administrator.

## Safety and automation

- Guest registration and attachment mutation require authoritative local guest ownership/type from `/etc/pve/.vmlist`. Remote, missing and unverified guests are refused before mutation. Orphaned attachment cleanup and migration handoff require later explicit coordination; do not bypass the guard.
- Mount/unmount and attach/detach core commands share a local lock. This is not a transaction spanning systemd policy changes, configuration writes, migration or multiple nodes.

- `--yes` skips only share-removal confirmation. `--lazy` explicitly permits lazy unmount fallback, not forced unmount. Avoid both unless appropriate.
- Normal unmount is attempted first; if busy, interactive mode can ask for permission to terminate mount users. Noninteractive automation should not supply a TTY.
- Attachment actions check identity and read back native configuration. A nonzero result can still leave partial changes; inspect before retrying.
- Mutating JSON commands return a textual output envelope, not a complete new inventory. Re-query status after actions and distinguish OS exit code from actual state.
- For valid JSON schema and nullable fields see [status contract](status-contract.md).
