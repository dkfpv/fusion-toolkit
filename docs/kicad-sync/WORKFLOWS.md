# KiCad ↔ Fusion sync: project setups

How to arrange files and documents so the sync stays out of your way. For the buttons and commands themselves see the [user guide](README.md).

## One board, one Fusion document

A Fusion document holds one linked board. Importing a second board into the same document is refused.

For a product with an enclosure, keep the board in its own document and bring it into the enclosure by reference:

1. Create a Fusion design for the board and import the PCB there (**Import PCB…**). Save it.
2. In the enclosure assembly, **Insert into Current Design** the board document.
3. Sync in the board document. The enclosure assembly picks the changes up through Fusion's normal "out of date" reference update.

A product with several boards uses one board document per PCB, all inserted into the same assembly.

To move a connector so that it fits the enclosure, open the board document itself, move the part there, then **Check for changes** and **Send**. The sync looks at the active document, so it does not see a board that is being edited in place from the assembly.

## The daily loop

- **KiCad → Fusion.** Save in KiCad. The panel opens with the incoming changes; tick and **Receive**.
- **Fusion → KiCad.** Move parts or edit the outline sketch, **Check for changes**, tick and **Send**. Then in KiCad use **File → Revert** to load the written file, run DRC and fix the copper: tracks are not moved with the part.
- **New or removed footprints, changed 3D models.** **Geometry and recovery → Rebuild geometry from KiCad**. Send or undo Fusion edits first. Joints and projections to the old board need reattaching afterwards.

KiCad does not see a file that changed on disk while the board is open. If you keep editing without reverting, your next save overwrites what Fusion sent. The snapshot from before the send is still in `.fusion-sync/snapshots/`.

## What is stored where

| Where | What |
|---|---|
| `<board folder>/.fusion-sync/<board>-fusion-link.json` | The baseline: the state of both sides at the last sync. Changes are measured against it. |
| `<board folder>/.fusion-sync/snapshots/` | A copy of the PCB from before every send and rollback, with a `manifest.json`. |
| `<board folder>/.fusion-sync/*.step`, `*.dxf`, `*-export.json`, `*-interface.json` | Exports made for Fusion. They can be deleted; they are regenerated. |
| The Fusion document | The path of the PCB and one tag per linked component (attribute group `KiCadSync`). |

Snapshots and `<board>-substrate-*.step` files are not cleaned up automatically. Delete old ones when the folder grows.

## Git

`.fusion-sync/` holds large generated files. A reasonable `.gitignore` for a KiCad project:

```gitignore
.fusion-sync/*
!.fusion-sync/*-fusion-link.json
```

This keeps the baseline in the repository and leaves exports and snapshots local. Ignore the whole folder instead if only one person syncs with Fusion.

Switching branches changes the PCB under the baseline. The panel then shows the difference between the branches as incoming KiCad changes, which is correct: receive them, or switch back.

## Moving or copying a project

- **Moving the folder** (or cloning it somewhere else): keep `.fusion-sync/` beside the PCB. Open the Fusion document; the panel shows **pcb file not found** and a **Locate PCB…** button. Pick the PCB in its new place. The choice is refused if the file has a different name or none of the linked components exist in it.
- **Renaming the `.kicad_pcb`** is not supported: the baseline and the Fusion link are stored under the board's file name. Import the renamed board into a new Fusion document.
- **Copying a project to fork a board**: the copy carries the baseline, but the Fusion document still points at the original. Import the copy into a new Fusion document.

## Working with someone else

The Fusion document stores the PCB's path on the computer that imported it. A colleague who opens the same cloud document sees **pcb file not found** and uses **Locate PCB…** to point at their own checkout, which needs the baseline file (see Git above). Each **Locate PCB…** rewrites the stored path in the document, so two people taking turns will each be asked again after the other saves. One person doing the syncing per board is the smooth setup today.

## Large boards

The first read of a board after each save takes a few seconds for a multi-megabyte file (about 5 s for a 15 MB board on an M-series Mac); later checks of the same saved version are instant. The add-in reads a changed board in the background before the panel asks for it. A **Send** reads the board twice more to verify that nothing but the selected items changed, so expect Fusion to pause for that long.
