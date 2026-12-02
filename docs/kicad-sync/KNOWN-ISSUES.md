# KiCad ↔ Fusion sync: known issues

Found in a code audit in December 2026 and not fixed yet. Design limits that are intended (mechanical data only, one board per document, saved files only) are listed in the [user guide](README.md#current-limits). Workarounds for the messages are in [TROUBLESHOOTING](TROUBLESHOOTING.md).

## Outline

- **Sending an outline rewrites all of Edge.Cuts.** Every outline item gets a line width of 0.1 mm and a new UUID, and the items move to the end of the file. KiCad groups that contained outline items lose them, and the git diff is larger than the change.
- **Beziers and text on Edge.Cuts stop the board from loading** (`Unsupported Edge.Cuts item`).
- **Outline drawn inside footprints is ignored.** Edge.Cuts graphics that belong to a footprint (edge connectors, castellated modules, slots) are in the 3D board but not in the outline sketch. A board whose outline is only closed by such a footprint cannot receive outline changes.
- **Polygons with arc segments** on Edge.Cuts are read as straight-sided.

## Components

- **Parts whose model is rotated ±90° about Y in the footprint cannot be rotated.** A rotation in Fusion is reported as a tilt, and a rotation from KiCad fails verification and is rolled back. Moving them works.
- **Selection is by reference designator.** Two footprints with the same reference (several `REF**`, duplicated logos) are always selected together.
- **Unlinked components are not listed.** After an import the panel does not say which components could not be matched to a footprint.
- **A copied linked component blocks every operation** with `Duplicate Fusion UUID mapping` and a UUID instead of a reference.

## Panel and add-in

- **A busy port 18766 stops the add-in from starting**, although the panel does not need the port (only the command line does).
- **The confirmation box lists every pending change**, not only the ticked ones, and can outgrow the screen on a large change set.
- **An export that finishes while a Fusion command is active is discarded** and has to be started again.
- **Only the latest snapshot can be restored from the panel.** Older ones need the command line.
- **Toolbar buttons have no icons.**
- **Incoming rows do not show the distance moved**, and there is no select-all or filter.
- **Old geometry accumulates in the Fusion document.** Each rebuild and each received outline keeps the previous geometry hidden; there is no clean-up action.
- **`.fusion-sync` grows without limit**: snapshots and `-substrate-*.step` exports are never removed.

## Files and platforms

- **Renaming the `.kicad_pcb` breaks the link.** Moving the folder is supported, renaming the file is not.
- **No KiCad version check.** With KiCad 9 or older the export fails with KiCad's usage text.
- **A send still pauses Fusion on large boards** (about 13 s for a 15 MB board), because the board is parsed before and after the edit on Fusion's UI thread.
- **macOS only.** File locking uses `fcntl`, and `kicad-cli` is searched only in macOS locations.

## Command line

- `link --keep-fusion-baseline` is accepted and has no effect.
- A command-line `import` of a board whose STEP import takes longer than two minutes times out on the client side while Fusion finishes; run `kicad-fusion-sync link BOARD` afterwards.
