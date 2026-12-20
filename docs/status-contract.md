# JSON status contract — schema version 1

The v2 CLI is the current integration surface. Consume its observed inventory, not the historical attachment flag or the exit code of the last action.

## Commands and envelope

```bash
pve_share_manager.sh --json list --check-connectivity
pve_share_manager.sh --json attachments
pve_share_manager.sh --json status --probe-vms --check-connectivity
```

Inventory responses include:

| Key | Type | Meaning |
|---|---|---|
| ok | boolean | Overall command completion; not a guarantee every probe succeeded |
| exit_code | integer | Command return status (also returned to caller) |
| schema_version | integer | Currently 1 |
| node | string | Local PVE node |
| observed_at | string | UTC ISO 8601 inventory timestamp |
| errors | array of strings | Record/probe warnings; may be nonempty even if ok is true |
| shares | array | Included by list/status |
| attachments | array | Included by attachments/status |

Example (illustrative output; illustrative IDs are not literal IDs to use in commands):

```json
{
  "ok": true,
  "exit_code": 0,
  "schema_version": 1,
  "node": "pve-example",
  "observed_at": "2026-12-19T18:00:00+00:00",
  "errors": [],
  "shares": [{
    "id": "11111111111111111111111111111111",
    "name": "media",
    "dsm_ip": "nas.example.internal",
    "mount_point": "/mnt/nas/media-11111111111111111111111111111111",
    "mount_state": "matching",
    "mounted": true,
    "nas_reachable": true,
    "service_enabled": false,
    "unit_file_state": "disabled",
    "service_active": "inactive"
  }],
  "attachments": [{
    "id": "22222222222222222222222222222222",
    "type": "vm",
    "vmid": "901",
    "owner_node": "pve-example",
    "ownership": "local",
    "share_id": "11111111111111111111111111111111",
    "subdir": "",
    "guest_path": "/mnt/media",
    "recorded_slot": "0",
    "dirid": "sm222222222222",
    "recorded_attached": true,
    "configured": true,
    "runtime": "matching",
    "observed_slot": "0",
    "mapping_matches": true,
    "observed_guest_paths": ["/mnt/media"],
    "slot_conflict": false,
    "attached": true,
    "service_enabled": false,
    "unit_file_state": "not-found",
    "service_active": "inactive"
  }]
}
```

## Host share fields

| Field | Type | Interpretation |
|---|---|---|
| id, name, dsm_ip, mount_point | string | Registered identity and location; not a credential |
| mount_state | string enum | matching, absent, conflict, unknown |
| mounted | boolean or null | True only for matching; false for absent/conflict, null for unknown |
| nas_reachable | boolean or null | TCP/445 connection succeeded, failed, or probe not requested |

The host mount must match the expected CIFS filesystem, source `//HOST/SHARE`, exact mount point and filesystem root. Multiple mount entries at the target are treated as conflict. Matching does not prove that remote I/O or authentication still works. NAS reachability is only a TCP connect test, not an SMB login or a read/write test.

## Attachment fields

| Field | Type | Interpretation |
|---|---|---|
| id, share_id | string | Attachment identity and reference to share |
| type | string | lxc or vm |
| vmid | string | Guest ID, encoded as a string |
| owner_node | string or null | Current guest owner from pmxcfs guest index |
| ownership | string enum | local, remote, unknown relative to the reporting node |
| subdir, guest_path | string | Registered relative directory (empty=root) and absolute guest target (may be empty for VM) |
| recorded_slot, dirid | string | Stored slot and VM mapping ID; empty when not recorded |
| recorded_attached | boolean | Last recorded intent/bookkeeping; not live proof |
| configured | boolean or null | Exactly one matching native PVE config entry, false if none/ambiguous, null if unavailable |
| observed_slot | string or null | Matching current slot, if uniquely identified |
| mapping_matches | boolean or null | For a configured VM, expected node/path mapping matches; null when not applicable/unavailable |
| slot_conflict | boolean or null | Conflicting recorded slot, duplicate match or LXC guest target; null when not established |
| attached | boolean or null | Configuration-derived convenience field; for a configured VM also requires mapping match |
| runtime | string enum | matching, absent, conflict, unknown |
| observed_guest_paths | array of strings or null | Observed matching LXC target or VM paths using exact VirtIO-FS tag; null if table not available |
| runtime_reason | optional string | Additional explanation of unavailable VM inspection |

The shared attachment definitions remain present in every node's inventory for compatibility. Only locally owned guests are probed. For remote or unknown ownership, observed configuration, runtime, mapping and service fields are unknown/null; do not aggregate them as a negative observation. Missing/unusable ownership is reported as an error. Treat the owner as an observation, not a migration lock.

Runtime is independently derived from guest mount tables, not service activity or config. For LXC, the check matches target, CIFS source and subdirectory root. For VM, it matches filesystem type, exact tag and root. An explicit VM guest path is checked at that target; if omitted the exact tag is searched across mount paths. VM agent inspection is opt-in; stopped/unavailable guests can report unknown (and stopped LXC currently produces a probe warning).

## Shared service fields

| Field | Type | Meaning |
|---|---|---|
| service_enabled | boolean or null | True for enabled, false for disabled/static/masked/masked-runtime/not-found; null for other/unavailable states |
| unit_file_state | string or null | Observed systemd unit file state |
| service_active | string or null | Observed systemd activity (e.g. active, inactive, failed) |

A disabled service may be active or a share may be manually mounted while its service is inactive. A missing unit is a known state, not itself a probe failure.

## State interpretation

| State | Meaning |
|---|---|
| matching | Exact expected identity observed |
| absent | Expected target or tag absent in usable mount table |
| conflict | Mount at target or observed tag does not match expected identity, including stacked entries |
| unknown | Insufficient evidence; not equivalent to absent or false |

For attachment conflicts also inspect `slot_conflict`, `mapping_matches` and the native configuration. Do not use configuration as a proxy for runtime.

## Other JSON responses

Mutations, help and argument errors use an output envelope without the inventory schema:

```json
{"ok":false,"exit_code":2,"output":"ERROR: Unexpected argument.\n"}
```

Exit code 0 indicates command success, 2 is used for usage/argument errors, and other nonzero codes indicate failure. Missing Python or failures before JSON serialization may result in non-JSON output. Clients must check process exit code, parse JSON, validate keys and handle partial failure. An action's success is not an atomic guarantee of the entire system state.

Single-resource mutations can additionally return a structured identity, e.g.:

```json
{"ok":true,"exit_code":0,"output":"...","resource":{"type":"share","id":"11111111111111111111111111111111"}}
```

The resource identifies the selected or committed record, not proof of completion; it can be present on failure. Registration returns an ID after its record is committed. Multi-resource operations and errors before resource selection can omit it. Use live inventory to verify the outcome. The inventory schema remains version 1 with additive fields.

## Polling and freshness

Inventory reads host mountinfo, current local guest configs and directory mappings, using native CLI/API fallbacks where needed. Identical probes and per-server connectivity results are cached within one invocation only. Individual child probes have bounded timeouts; total inventory duration depends on guest count and availability. A poll is not an atomic snapshot across all sources. Capture node and observation timestamp, preserve null/unknown and errors, distinguish stale/unreachable nodes, and avoid making mutations on the basis of an ambiguous result.

No credentials are included in the structured inventory schema. Diagnostic output and configuration paths should still be access-controlled.
