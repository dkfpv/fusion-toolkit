# Changelog

Notable changes to the fusion-toolkit add-ins and command-line tools. Versions follow the add-in manifests and `pyproject.toml`.

## Unreleased

### KiCad ↔ Fusion sync

- **Faster on large boards.** A board is parsed once per saved version and remembered, instead of four times per check. On a 15 MB board a check went from about 20 s to 5 s the first time and is instant afterwards; sending ten parts went from minutes to about 13 s. The add-in reads a changed board in the background.
- Moves of footprints that have no 3D body (fiducials, test points, logos) are accepted on receive instead of failing it.
- Board outlines with micron-sized gaps, which KiCad accepts, are treated as closed (ends within 0.01 mm count as joined). A real gap is reported with its coordinates.
- A component deleted in Fusion no longer blocks **Rebuild geometry from KiCad**.
- A moved project folder keeps its link and snapshots. The panel reports **pcb file not found** and offers **Locate PCB…**.
- **Import PCB…** on a document that already holds a board is refused at once, before any export runs.
- The panel resets when you switch to a Fusion document without a board.
- `rollback --snapshot` accepts a snapshot ID or file name.
- New documentation: project setups, troubleshooting, known issues, contributing.

Existing links keep working: the stored footprint fingerprints are unchanged.

### Removed

- Reading Fusion documents that were linked by the pre-2.0 internal tool, which tagged components under a different attribute group. Such a document shows as unlinked; import the board into a new Fusion document.

### Project

- MIT licence.

## 2.0.0

First version as fusion-toolkit.

- **KiCad ↔ Fusion sync:** import a saved KiCad 10 board into Fusion, three-way change review, selective receive and send of placements and board outline, geometry rebuild, snapshots and rollback, saved-file monitoring, `kicad-fusion-sync` command.
- **Parts Library:** download parts from LCSC/JLCPCB (EasyEDA), GrabCAD, TraceParts, links and local files into a library folder and insert them; `fusion-parts` command.
- Installer (`Install.command`, `install.py`) and optional Claude/Codex skills.
