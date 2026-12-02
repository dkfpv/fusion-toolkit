# KiCad ↔ Fusion sync: troubleshooting

Messages are quoted as the panel or the `kicad-fusion-sync` command shows them. Nothing here writes to your PCB except **Send** and **Rollback**, and both save a snapshot first.

## Setup

| What you see | What to do |
|---|---|
| No **KiCad: …** buttons in **Utilities → Add-Ins** | Open **Scripts and Add-Ins**, select **KiCadFusionSync**, click **Run**, tick **Run on Startup**. If it is not listed, run `Install.command` again and restart Fusion. |
| `KiCadFusionSync failed to start` with a traceback mentioning `Address already in use` | Another program (often a second Fusion window or an older add-in such as FusionMechSync) holds port 18766. Stop it and run the add-in again. |
| `kicad-cli not found` | Install KiCad 10 or newer in `/Applications`. For another location set `KICAD_CLI` to the full path of `kicad-cli`; for the panel that variable must be set for Fusion itself, so installing into `/Applications` is simpler. |
| `KiCad step export failed:` followed by KiCad's usage text | The installed KiCad is older than 10 and does not know the export options. Update KiCad. |
| `Fusion 360 Add-In bridge not reachable` (command line) | Fusion is not running or the add-in is stopped. Start it as in the first row. |
| The panel says `Open this panel inside Autodesk Fusion` | `sync-panel.html` was opened in a web browser. Use the **KiCad: Sync Panel** toolbar button. |

## Importing

| What you see | What to do |
|---|---|
| `This document already holds <board>` | The document is already linked. Use **Receive** or **Rebuild geometry** to update it, or switch to another Fusion document to import a different board. |
| `Use a separate Fusion document for another linked PCB` | Same cause, from the command line. |
| `KiCad found no 3D model for R1, R2, …` | Those footprints point at a model file KiCad cannot find, so they have no body in Fusion. Fix the 3D model path in the footprint properties (boards from older KiCad versions often reference `.wrl` files that are no longer shipped; pick the `.step`), save, then **Rebuild geometry**. |
| `Unsupported Edge.Cuts item: gr_curve` | The outline contains a Bezier curve. Replace it with arcs and lines in KiCad. Text on Edge.Cuts gives the same message with `gr_text`: move it to another layer. |
| A component is in Fusion but never shows up as changed | It was not linked. A component is linked only when its model name and position match exactly one footprint. Parts whose STEP file contains sub-assemblies, and footprints with several 3D models, stay unlinked; a rebuild moves them. |
| Import takes minutes | KiCad's STEP export is slow for boards with many models. The limit is four minutes per export. |

## Checking for changes

| What you see | What to do |
|---|---|
| **pcb file not found** | The PCB is no longer where it was when linked. Click **Locate PCB…** and pick it. See [moving a project](WORKFLOWS.md#moving-or-copying-a-project). |
| `No sync data for this board there` | The `.fusion-sync` folder did not move with the PCB. Move it from the old location next to the PCB and try again. |
| `Board has no sync baseline. Import or explicitly link it first.` | The baseline file is missing (deleted, or ignored by git on a fresh clone). Make sure KiCad and Fusion show the same state, then run `kicad-fusion-sync link /path/board.kicad_pcb`. This accepts the current state of both sides as the starting point. |
| `Legacy link baseline` | The board was linked by an older version. Same fix as the row above. |
| `Link belongs to another PCB path` | The baseline beside the PCB was made for a file with a different name. The board was renamed; see [WORKFLOWS](WORKFLOWS.md#moving-or-copying-a-project). |
| `The active Fusion document is linked to a different PCB` | The command line named one board while Fusion has another document in front. Activate the right document. |
| `Duplicate Fusion UUID mapping: …` | A linked component was copied in Fusion, so two components claim the same footprint. Delete the copy. |
| `Multiple linked PCB instances found` | Two board assemblies in one document. Keep one board per document. |
| `Linked Fusion component was deleted` | Undo the deletion in Fusion, or use **Rebuild geometry from KiCad** to bring the component back. The footprint is never deleted from the PCB. |
| `Z movement, tilt, or side changes cannot be sent` | The part was lifted, tilted or flipped. Undo that move; only in-plane position and rotation can be sent. Parts whose 3D model is rotated 90° about Y in the footprint report this for a plain rotation too (see [known issues](KNOWN-ISSUES.md)). |
| A row reads `placement (no 3D body in Fusion, nothing to move)` | Normal for fiducials, test points and logos. Receiving it just records the new position. |
| Rows of kind `added`, `removed` or `geometry` are greyed out | They need **Geometry and recovery → Rebuild geometry from KiCad**. |
| The panel still shows old Fusion changes | Fusion moves are not watched. Click **Check for changes**. |

## Receiving and sending

| What you see | What to do |
|---|---|
| `Finish the current Fusion command first` | A Fusion command (sketch, Move dialog, …) is active. Finish or cancel it and click again. |
| `KiCad changed since the displayed preview` / `PCB changed since preview` | The file was saved again after the list was built. **Check for changes** and review again. |
| `Another synchronization is running for this PCB` | A command-line sync and the panel are working on the same board. Wait for the first to finish. |
| `Resolve selected conflicts before …` | The item changed on both sides. Choose **Keep KiCad for receive** or **Keep Fusion for send** in the conflict box, or untick the item. |
| `Selected KiCad footprints are locked` | Unlock the footprint in KiCad, save, and check again; or untick it. |
| `… is grounded; unground it before receiving changes` | The Fusion component is grounded. Unground it. |
| `Fusion constraints prevented the requested placement: J1` | A joint holds the component, so it could not be moved to the KiCad position. Nothing was changed. Remove or suppress the joint. |
| `Outline is not closed: N loose or branching end(s), the first near X …, Y … mm` | The outline has a gap or a T-junction at those board coordinates. Close it there, in the Fusion sketch when sending or in KiCad when receiving. Gaps up to 0.01 mm are accepted. |
| `Outline sketch supports lines, circular arcs, and circles only` | The outline sketch contains a spline or ellipse. Replace it. |
| `No closed Fusion outline selected` | The outline sketch is empty or missing. Select a sketch and use **Use selected outline sketch**. |
| `Send or undo Fusion changes before rebuilding` | A rebuild replaces all Fusion geometry. Send your Fusion moves first, or undo them. |
| `Export finished. Finish your current Fusion command, then retry the update.` | A command was active when the background export completed. Finish it and click the action again. |
| KiCad still shows the old positions after a send | KiCad does not reload changed files. Use **File → Revert**. |

## Getting back

- **Undo a send:** **Geometry and recovery → Rollback PCB…** restores the file from before the last send (and saves the current file as a recovery copy first). Older snapshots: `kicad-fusion-sync rollback BOARD --list`, then `--snapshot ID`. Fusion is not changed by a rollback: the restored positions show up as incoming changes to receive.
- **A snapshot by hand:** the files in `.fusion-sync/snapshots/` are ordinary `.kicad_pcb` files. Copy one over the board.
- **Start over:** delete the board assembly from the Fusion document (or use a new document) and import again.

## Reporting a problem

Include the message, the output of `kicad-fusion-sync status` and `kicad-fusion-sync --json diff BOARD`, the KiCad and Fusion versions, and if possible the board file.
