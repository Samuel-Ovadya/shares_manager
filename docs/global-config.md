# Global configuration — schema v1 and standalone writer

The configuration manager provides a read-only validator, catalog reader and import preview, plus a restricted root-only standalone writer. It does not implement clustered writes, credential distribution, mount operations, a watcher, or a web API. Read-only commands never create configuration files or directories.

## Model

Canonical directory: `/etc/pve/share-manager/shares/`. Each published record is named `<id>.json` and contains exactly the following fields:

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
| revision | Positive integer bounded by JavaScript's exact-integer range; writes check the expected revision |
| id | Global opaque 32 lowercase hexadecimal ID, suitable for the existing CLI's explicit ID argument |
| name, server, protocol | SMB export name, server IP or hostname, and smb |
| credential_ref | Opaque 32 lowercase hexadecimal reference only; not proof of provisioning; never a password |
| mount_point | Canonical absolute mount path, same on eligible nodes; no overrides in this initial schema |
| distribution | all-eligible-nodes or selected-nodes |
| default_mount_policy | manual, always, or on-demand |
| nodes | Map of node names to mount_policy overrides; with selected-nodes, these are the assigned nodes |

For new globally distributed definitions, the recommended default is on-demand. The eligible roster is an external, verified input; membership in it is not a readiness proof. A selected-node policy requires at least one explicit assignment. Mounting remains independent of guest attachments. Desired policy is not actual mount or systemd state. The watcher must always use CLI observations.

Collection validation rejects duplicate IDs, duplicate SMB endpoint identities (case-insensitive share and host spelling; canonical IP text), and identical or nested mount paths, conservatively even across different node assignments. DNS aliases are not resolved by this check. The schema rejects unknown fields, including observed runtime and inline credentials, duplicate JSON keys, invalid identities, noncanonical paths, symlinks and non-regular definition files. Schema validity does not authorize an endpoint or mount path: the standalone writer limits mount paths lexically to descendants of /mnt/nas and assignments to the local node. Before any runtime operation, the future CLI adapter must additionally verify real paths, resource ownership, credentials, current state and authorization.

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

Preview never writes, mounts, unregisters, enables or distributes anything. Candidate credential references do not prove that any secret exists. Reconcile the candidates against the global catalog before adoption. An existing duplicate logical share across nodes will require explicit identity reconciliation. Do not feed preview output back into the CLI as commands.

## Standalone publication

As root on a verified standalone PVE node, publish an individually reviewed definition:

```bash
python3 v2/config_manager.py validate candidate.json
python3 v2/config_manager.py apply candidate.json --expected-revision 0
python3 v2/config_manager.py list
```

Expected revision 0 means create only; the candidate must have revision 1. For a policy update, read the current record, increment its revision by one, and pass the previous revision as the expected revision. A stale revision fails without replacing the existing record. Identity, endpoint, mount path, credential reference and assignment removal are not editable through this workflow. No delete command exists. Only configuration metadata is changed; published mount policy is not an instruction to change runtime state in this slice.

The writer checks the standalone `/etc/pve/.members` form (nodename and integer version 0), the writable pmxcfs FUSE mount, absence of Corosync configuration and root permission. Unknown, read-only or clustered modes fail closed. A local exclusive lock serializes cooperating standalone writers; validation checks the entire catalog before publishing. The writer rechecks deployment mode before staging and before rename, writes a hidden temporary file in the destination directory, renames it and verifies the published contents. This is not a distributed lock or a guarantee of crash durability. If publication fails or its outcome is uncertain, read the catalog before retrying. Do not manually change the catalog or join/create a cluster concurrently with publication. Abandoned hidden temporary files are ignored by the reader; inspect them before cleanup.

Administrator-provided standalone live output on December 20, 2026 confirms validation, create-only publication and catalog read-back at revision 1, with the existing host mount, startup state and attached VM runtime unchanged in the final inventory. Publication safety and CAS are covered by 61 isolated tests; live stale-revision rejection, crash durability and concurrent pmxcfs writer testing are not claimed. Cluster mode remains supported for read-only operations and cannot publish until a validated native distributed locking and quorum contract is implemented. No destructive fallback is used.

## Next implementation

Standalone publication passed; review the [read-only watcher design](watcher-design.md) before implementing it, then design the queue and controlled operations. Establish the distributed write lock and migration/startup guard before production cluster writes. Deletion, assignment removal and credential provisioning require separate safe workflows.

## Tests

```bash
python3 v2/test_config_manager.py
```

61 isolated tests cover schema, policy resolution, import preview, file handling, malformed/duplicate JSON, deployment classification, CAS conflicts, concurrent serialization, publication failures and unsafe paths. Read-only commands are tested for absence of writes. No actual Proxmox node is required.
