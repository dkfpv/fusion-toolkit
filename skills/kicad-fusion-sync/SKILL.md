---
name: kicad-fusion-sync
description: Sync a saved KiCad 10+ board with its Autodesk Fusion 3D assembly on macOS using the kicad-fusion-sync CLI - import a PCB, review three-way changes, receive or send component placements and board outline, rebuild geometry, roll back the PCB. Use when the user mentions KiCad and Fusion together, ECAD/MCAD sync, moving parts or the board outline between them.
---

# KiCad ↔ Fusion sync

The `kicad-fusion-sync` command (in `~/.local/bin`, or `bin/kicad-fusion-sync` in the fusion-toolkit repo) talks to the **KiCadFusionSync** Fusion add-in on `127.0.0.1:18766`. It works on *saved* files only. Start with `kicad-fusion-sync status`; if the add-in is not reachable, ask the user to start Fusion and run KiCadFusionSync from Utilities → Add-Ins.

Put `--json` before the subcommand when you need to parse output.

| Goal | Command |
|---|---|
| First import of a board into the open Fusion design | `import BOARD.kicad_pcb` (`--no-open` exports only) |
| See what changed on each side | `diff BOARD.kicad_pcb` |
| Preview / receive KiCad changes into Fusion | `update BOARD --dry-run`, then `update BOARD [--ref J1 --ref J2]` |
| Receive a changed board outline/thickness | `update BOARD --ref "Board outline"` |
| Preview / send Fusion moves and outline to KiCad | `push BOARD --dry-run`, then `push BOARD [--ref J1] [--no-outline] [--no-components]` |
| Rebuild all geometry (new/removed footprints, changed models) | `update BOARD --replace-geometry` (send or undo Fusion edits first) |
| Undo a push | `rollback BOARD --list`, then `rollback BOARD --snapshot ID` |
| Report saved-file changes while editing | `watch BOARD` (never applies anything) |

Rules:
- Always dry-run and show the user the summary before `update` or `push`.
- Conflicts need an explicit choice: `--resolve kicad` (update) or `--resolve fusion` (push). Never pick a winner just to make a command succeed.
- After `push` or `rollback`, tell the user to reload the PCB in KiCad before editing, and to run DRC (copper is not rerouted).
- Do not use `link` to make pending changes disappear: it accepts both sides as the new baseline.
- Locked footprints, Z/tilt/side changes and ambiguous 3D models are reported as unsupported; don't work around them.
- Incoming items marked `no_3d_body` (fiducials, test points) have nothing to move in Fusion; receiving them only records the new position.
- A `missing_occurrence` item means a linked component was deleted in Fusion: ask the user whether to undo that or rebuild geometry; the footprint is never removed from the PCB.
- Sync data (baseline, snapshots, exports) lives next to the PCB in `.fusion-sync/`. If the project folder moved, the user clicks **Locate PCB…** in the panel; there is no command for it.
- For an error message, look it up in `docs/kicad-sync/TROUBLESHOOTING.md` of the fusion-toolkit repo before improvising.
