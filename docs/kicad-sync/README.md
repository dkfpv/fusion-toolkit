# KiCad ↔ Fusion sync

A local, saved-file co-design bridge for KiCad 10+ and Autodesk Fusion on macOS. Python 3.9+, standard library only, no AI or cloud service involved.

## Start

Install with the repository's `Install.command` (see the main README). In Fusion, open **Utilities → Add-Ins → Scripts and Add-Ins**, run **KiCadFusionSync** and tick **Run on Startup**. Open **KiCad: Sync Panel** from the Add-Ins toolbar.

Open the sync panel through Fusion's toolbar. Opening `sync-panel.html` directly in a normal browser only shows a preview with setup instructions; it cannot open Fusion's PCB file picker or run sync actions.

1. **Import PCB…**: choose a saved `.kicad_pcb`. STEP/DXF export runs in the background; do not switch documents during import. Part documents are converted to Hybrid mode to support child components. Each PCB gets its own assembly container and exact, board-local interface sketch.
2. Save changes in KiCad. While this add-in runs, a stable file change opens the sync panel with incoming changes. There is no automatic geometry application.
3. **Receive selected changes** updates linked placements and receives board outline/thickness changes. Outline updates replace only the PCB substrate and interface sketch; component occurrences stay in place. **Send selected changes** writes Fusion placements/outline to the saved PCB after review.
4. For changed models or added/deleted footprints, use **Geometry and recovery → Rebuild geometry from KiCad**. Send or undo Fusion changes first. A rebuild receives the whole board, preserves its assembly transform, and retains the previous assembly hidden.
5. After a push or rollback, **reload the PCB in KiCad before further editing**. This bridge does not update KiCad's open in-memory editor. Run DRC and repair routing after moving routed components.

## Change review

The panel reports **Up to date**, **KiCad changed**, **Fusion changed**, **Both changed**, or **Conflict**. “Check for changes” compares live Fusion state with the saved PCB and the last accepted baseline. Select individual references and use **Show** to highlight their 3D occurrences. Choose an explicit “Keep KiCad” or “Keep Fusion” policy for selected placement conflicts. Locked KiCad footprints cannot be moved by a push.

Notifications monitor the active linked Fusion document every two seconds and require two stable file observations. They are deferred during active Fusion commands. A file version is notified once; the bridge's own successful writes are acknowledged without another notification. Closing Fusion or stopping the add-in stops notifications. Unsaved KiCad edits are invisible. Use **Check for changes** to refresh the panel after moving objects in Fusion.

The generated interface sketch reproduces exact lines, arcs, polygons/rectangles (as segments), and Edge.Cuts circles. Construction circles mark mounting footprints with UUIDs; ordinary circles are board cutouts regardless of diameter. Moving a construction marker can send a mounting-hole footprint move. The imported substrate hole geometry requires a rebuild afterward. Edit the linked sketch, use **Use selected outline sketch**, or create a board-local sketch named `ECAD_Outline` to explicitly choose the outline source. Unsupported splines/ellipses are rejected rather than silently discarded.

## CLI

```sh
kicad-fusion-sync status
kicad-fusion-sync import /path/board.kicad_pcb
kicad-fusion-sync import /path/board.kicad_pcb --no-open  # export only
kicad-fusion-sync diff /path/board.kicad_pcb
kicad-fusion-sync update /path/board.kicad_pcb --dry-run
kicad-fusion-sync update /path/board.kicad_pcb --ref J1 --ref J2
kicad-fusion-sync update /path/board.kicad_pcb --ref J1 --resolve kicad
kicad-fusion-sync update /path/board.kicad_pcb --replace-geometry
kicad-fusion-sync push /path/board.kicad_pcb --dry-run
kicad-fusion-sync push /path/board.kicad_pcb --ref J1 --no-outline
kicad-fusion-sync push /path/board.kicad_pcb --ref J1 --resolve fusion
kicad-fusion-sync push /path/board.kicad_pcb --no-components
kicad-fusion-sync rollback /path/board.kicad_pcb --list
kicad-fusion-sync rollback /path/board.kicad_pcb --snapshot SNAPSHOT_ID   # or the snapshot's file name
kicad-fusion-sync watch /path/board.kicad_pcb
```

Place `--json` before the subcommand for structured output. `watch` runs in the terminal until interrupted; it reports changes and never applies them. `import PCB --no-open --force` regenerates exports even if the PCB hash is unchanged. `link` establishes a new baseline deliberately; it is not an update command and acknowledges the current state of both applications.

## Recovery and migration

Artifacts live beside the PCB under `.fusion-sync/`, namespaced by the PCB stem. If you move the project folder, move `.fusion-sync/` with it; the panel then reports **pcb file not found** and **Locate PCB…** points the Fusion document at the new location. Renaming the `.kicad_pcb` file itself is not supported yet. Schema 2 baselines store all footprint mechanical state and the actual Fusion state, rather than only a file hash. Legacy links require one explicit import/link after checking both sides. Existing baselines are never silently upgraded by a diff/push.

Every push creates a checksum-verified snapshot before an atomic PCB replacement. Concurrent bridge operations use a per-board lock; the file checksum is checked immediately before replacement. Rollback saves a recovery snapshot of the current PCB first and does not pretend to update Fusion. Partial send/receive operations advance only the accepted items in the baseline, so other pending changes remain visible.

The bridge only listens on `127.0.0.1:18766`. It does not upload designs or save cloud documents. Fusion attributes are stored in the `KiCadSync` group; documents linked by earlier versions (group `Legacy`) keep working.

## Current limits

- One active linked PCB instance per Fusion document. Multiple PCBs can use separate documents; no multi-board dashboard yet.
- Mechanical co-design only: X/Y placement, in-plane rotation, outline, and mounting markers. No routing, nets, schematic editing, rigid-flex folding, or automatic clearance/DRC repair.
- Z, tilt, and side changes are reported as unsupported and must be undone. A linked component deleted in Fusion is never deleted from the PCB: undo the deletion, or use **Rebuild geometry from KiCad** to bring it back.
- Footprints with no 3D body in Fusion (fiducials, test points, logos) are listed when they move in KiCad; receiving them only records the new position, since there is nothing to move.
- Initial 3D matching requires a unique model-name/position match before UUID tagging. Ambiguous or missing models stay unlinked. Several models per footprint are not supported for incremental placement; use a full geometry rebuild.
- Rebuilds preserve the board transform, but create new geometry identities. Existing joints, projected faces, and other external references are not automatically transferred. Outline-only receives retain the component occurrences but replace board faces, so references to those faces may need reattachment. The old assembly remains hidden for reference/recovery.
- Circle markers do not support changing drill diameter or creating a new KiCad mounting-hole footprint. True Edge.Cuts cutouts can be changed through the outline sketch.
- When the outline is read from the board solid (no outline sketch), round holes and oval slots count as outline only if KiCad has them on Edge.Cuts at that spot; pin, via and slotted-pad drills are ignored. To move or add a round or slotted cutout from Fusion, use the outline sketch. Cutouts of other shapes drawn on the solid are sent as outline.
- Saved-file monitoring does not watch referenced 3D-model files or library changes. Force a geometry rebuild after changing those assets.
- Local edits in KiCad's open editor can overwrite external writes. Save/reload discipline is required until a KiCad IPC companion is implemented.
- Outline closure validation catches open/branched/zero-length edges (ends within 0.01 mm count as joined); KiCad DRC is still required for self-intersections, clearances, connectivity, and manufacturing checks.
- Full live Fusion verification is separate from the automated tests.

Bugs that are not design limits are tracked in [KNOWN-ISSUES.md](KNOWN-ISSUES.md).

## Development

```sh
python3 -m unittest discover -s tests -t .
```

See the [technical specification](SPECIFICATION.md) and [CONTRIBUTING](../../CONTRIBUTING.md).

## More

- [Project setups](WORKFLOWS.md): enclosure assemblies, git, moving a project, working with others, large boards.
- [Troubleshooting](TROUBLESHOOTING.md): every message and what to do about it.
- [Known issues](KNOWN-ISSUES.md): what does not work yet.
