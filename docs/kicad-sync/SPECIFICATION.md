# Sync protocol and invariants — version 2

The CLI/core and Fusion add-in use the same named bridge operations: `status`, `get_active_pcb_info`, `extract_pcb_state`, `tag_pcb_occurrences`, `import_board`, `apply_placements`, `replace_board_geometry`, `update_board_outline`, and `create_interface_sketch`. The standalone bridge is `127.0.0.1:18766`. Legacy `import_step`/`create_pcb_sketch` inputs are accepted by the add-in as aliases, but new callers use the documented operations.

## Coordinates and identity

KiCad millimeters map to Fusion centimeters as `x = X/10`, `y = -Y/10`. All mechanical comparisons happen in the PCB container frame. Incremental placement updates retain the occurrence identities, multiply relative transforms by the container transform, preserve Z and bottom-side orientation, and verify the resulting positions. UUIDs identify footprints after initial matching; duplicate mappings fail closed. Reference designators are displayed to the user and accepted for selective operations.

Only unique model-name and expected-position matches within 0.1 mm are used to bootstrap UUID tags. No unbounded nearest-neighbor fallback is allowed. Per-footprint model offset is rotated into board coordinates; yaw is calibrated against the actual imported occurrence baseline.

## Baseline and three-way comparison

`<board>-fusion-link.json` schema 2 contains the accepted KiCad footprint map, exact normalized outline, thickness, and actual Fusion occurrence/outline states. Each component's geometry fingerprint is independent of its position and board-frame pad/text rotation. A component can be:

- Incoming: saved KiCad differs from its accepted state.
- Outgoing: Fusion differs from its accepted state.
- Conflict: both changed the same item to different values.
- Unsupported: missing linked geometry (`missing_occurrence`), a non-planar Fusion move (`non_planar`), or no usable Fusion outline (`no_outline`). Only `missing_occurrence` items allow a geometry rebuild, since rebuilding is how a deleted component returns.
- Without a body: a footprint with no linked occurrence in the baseline or in Fusion. Its KiCad moves are incoming with `no_3d_body`, and receiving them only advances the baseline.

Identical convergent placement changes are not conflicts. A push never converts an incoming-only placement into an outgoing edit. Partial acceptance advances only the selected component baselines, plus the outline baseline when explicitly sent. A failed operation does not establish a new baseline. Full geometry rebuilds require all Fusion changes to be sent or undone.

## File integrity

A tokenizer understands quoted strings, escapes, comments, and balanced expression boundaries. Source spans enable exact replacement of selected footprint `(at ...)` nodes and pad/property/text orientation nodes. Local pad coordinates are retained. Unrelated nodes, including segments, vias, zones, nets, and settings, must remain structurally identical. Footprint geometry fingerprints are checked before commit. Edge.Cuts replacements support closed line/arc/circle loops and preserve all other layers.

Push sequence: acquire per-board advisory lock → read baseline and both states → check selected conflicts and locks → construct/validate candidate → save unique pre-push snapshot → checksum compare → atomic replace → advance selected baselines. The advisory lock coordinates bridge instances; a last-moment checksum check also detects external changes. It is not an exclusive lock on KiCad's in-memory editor. Rollback validates snapshot checksums and saves the displaced state as a recovery snapshot.

## Export and geometry replacement

Exports are staged in a temporary directory. Both exit status and output existence are checked, and the PCB hash must remain unchanged throughout export. STEP uses explicit `--user-origin 0x0mm`; DXF uses explicit single-file mode in millimeters. An empty board can be linked and receive its first sketch outline without attempting an invalid STEP export.

A geometry rebuild imports a new container at the old container transform. The old container is marked `sync_history` and hidden only after import/sketch creation succeeds. History containers are excluded from extraction, tagging, and matching. Old geometry remains in the Fusion document; the operation does not transfer external face/joint references.

## Fusion execution and monitoring

Every Fusion API operation is performed on its main thread through a custom event. Export work runs in a Python worker thread. A timer enqueues change checks; no Fusion model/UI calls occur in the watcher thread except the documented `fireCustomEvent` signal. File changes require two stable observations. Notifications show the panel, once per changed file version. Polling and receive/rebuild actions defer or fail clearly while another Fusion command is active.

The panel renders untrusted reference names with DOM `textContent`/text nodes and accepts only predefined actions. It shows incoming/outgoing changes, conflict policy, component selection/highlighting, last synchronization, geometry rebuild, and recovery. It never applies changes automatically.

## Reading the board

A board file is parsed once per saved version. The mechanical state (footprints, outline, thickness) is kept in memory under the file's SHA-256, for the two most recent versions, and every caller receives its own copy. The add-in's watcher thread reads a changed board before the UI thread asks for it; this is file reading only, no Fusion API. A send parses the board before and after the edit to verify preservation, and stores the verified result so the following check does not parse again.

The footprint geometry fingerprint is the SHA-256 of the footprint's parsed tree with its own position set to the origin and the board-frame angles of pads, properties and texts turned back by the footprint rotation. It is persisted in baselines and must not change between versions.

Outline closure is checked with a 0.01 mm tolerance: endpoints closer than that are one node, and edges shorter than that are ignored as slivers bridging a gap. Every node must join exactly two edges.

## Relocation

The baseline and snapshots are found by their location beside the PCB. A baseline whose recorded path has the same file name in another folder is accepted as moved, and the recorded path is rewritten at the next sync; a different file name is rejected. Snapshot files are looked up beside the manifest when their recorded absolute path no longer exists. The Fusion document records the PCB path in attributes on the root component and the PCB container; **Locate PCB…** rewrites both after checking the file name, the presence of a baseline, and that at least one linked component UUID exists in it.

## Deferred work

A KiCad IPC companion, dependency-file watching, multi-board document selection, transfer of external references across geometry replacement, richer hole/slot editing, and automatic interference/DRC checks remain separate work. This version does not claim those capabilities.

## Receiving outline changes

Outline/thickness rows are selectable in the normal receive action. A background `--board-only` STEP export stages only the PCB solid. The adapter imports it under the existing PCB container, retains the previous substrate/sketch hidden, and preserves linked component identities and placements. It verifies the new sketch and substrate detection before accepting the baseline. Fusion position snapshots and assembly-context position handling prevent timeline recomputation from silently reverting component moves. A failed update restores previous geometry and placements; the KiCad source file is never written by a receive operation.
