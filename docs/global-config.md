# Global configuration — schema v1 and read-only foundation

This slice defines the format for global SMB share definitions and supplies a read-only validator, catalog reader and import preview. It does not implement a privileged writer, credential distribution, mount operations, a watcher, or a web API. No configuration files or directories are created by these commands.

## Model

Planned canonical directory: `/etc/pve/share-manager/shares/`. Each published record is named `<id>.json` and contains exactly the following fields:

```json
{
  "schema_version": 1,
  "revision": 1,
  "id": "11111111111111111111111111111111",
  "name": "media",
  "protocol": "smb",
  "server": "nas.example.internal",
  "credential_ref": "11111111111111111111111111111111",
  "mount_point": "/mnt/nas/media-11111111111111111111111111111111",
  "distribution": "all-eligible-nodes",
  "default_mount_policy": "on-demand",
  "nodes": {
    "pve01": {"mount_policy": "always"},
    "pve02": {"mount_policy": "manual"}
  }
}
```

| Field | Meaning |
|---|---|
| schema_version | Exactly 1 |
| revision | Positive integer bounded by JavaScript's exact-integer range; future writes will check the expected revision |
| id | Global opaque 32 lowercase hexadecimal ID, suitable for the existing CLI's explicit ID argument |
| name, server, protocol | SMB export name, server IP or hostname, and smb |
| credential_ref | Opaque 32 lowercase hexadecimal reference only; not proof of provisioning; never a password |
| mount_point | Canonical absolute mount path, same on eligible nodes; no overrides in this initial schema |
| distribution | all-eligible-nodes or selected-nodes |
| default_mount_policy | manual, always, or on-demand |
| nodes | Map of node names to mount_policy overrides; with selected-nodes, these are the assigned nodes |

For new globally distributed definitions, the recommended default is on-demand. The eligible roster is an external, verified input; membership in it is not a readiness proof. A selected-node policy requires at least one explicit assignment. Mounting remains independent of guest attachments. Desired policy is not actual mount or systemd state. The watcher must always use CLI observations.

Collection validation rejects duplicate IDs, duplicate SMB endpoint identities (case-insensitive share and host spelling; canonical IP text), and identical or nested mount paths, conservatively even across different node assignments. DNS aliases are not resolved by this check. The schema rejects unknown fields, including observed runtime and inline credentials, duplicate JSON keys, invalid identities, noncanonical paths, symlinks and non-regular definition files. Schema validity does not authorize an endpoint or mount path: the future writer and CLI adapter must enforce eligible nodes, allowed mount roots, real paths, resource ownership, credentials, current state and authorization.

Attachments continue to use the existing CLI records under `/etc/pve/share-manager/attachments/`; no duplicate attachment state is introduced.

## Usage

From the repository root using Python 3, without installing anything:

```bash
python3 v2/config_manager.py validate candidate.json
python3 v2/config_manager.py list --directory /path/to/test/definitions
python3 v2/config_manager.py list
```

An unavailable directory or invalid record produces a structured error and a nonzero exit code, never an assumed empty inventory. The default location may not exist yet; do not create it as a side effect of a read.

### Preview adoption of legacy local registrations

Run on the node with the new CLI already installed:

```bash
set -o pipefail
pveshare --json list | python3 v2/config_manager.py preview-import
```

The CLI's `list` mode avoids unrelated guest-agent probe warnings. Preview preserves each current 32-hex ID, server, share name and mount path. Known enabled startup maps to always; known disabled maps to manual, independently of whether the share is mounted. Unknown startup policy, partial/error inventory, and legacy non-UUID identity require explicit review. Candidates initially use selected-nodes containing only the observation node, so adopting an existing share never implicitly authorizes new nodes. Expanding it to all eligible nodes and provisioning credentials are separate authorized operations.

Preview never writes, mounts, unregisters, enables or distributes anything. Candidate credential references do not prove that any secret exists. Reconcile the candidates against the global catalog before any future adoption. An existing duplicate logical share across nodes will require explicit identity reconciliation. Do not feed preview output back into the CLI as commands.

## Next implementation

Implement a restricted configuration writer with expected-revision checks, atomic publication semantics and protection against concurrent writes. A standalone node may support local serialization; a clustered deployment needs verified cluster synchronization and quorum handling. No local lock is assumed to be a distributed lock. Finalize safe deletion/assignment removal, credential provisioning and read-only watcher consumption after the writer contract is established. No standalone or live multi-node writes have been tested by this slice.

## Tests

```bash
python3 v2/test_config_manager.py
```

42 isolated tests cover the schema, policy resolution, import preview, file handling, malformed/duplicate JSON, conflict detection, and absence of writes. No actual Proxmox node is required.
