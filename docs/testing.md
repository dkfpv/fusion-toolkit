# Testing

## Automated (any machine)

```sh
python3 -m unittest discover -s tests -t .
node tests/parts/panel.test.js
```

- `tests/kicad_sync`: KiCad S-expression parsing and exact rewrites, three-way diff, conflicts, locks, snapshots/rollback, outline handling, and the add-in's import/rebuild logic against a fake Fusion API.
- `tests/parts`: source detection, EasyEDA parsing (with recorded responses), ZIP safety, library add/search/edit/remove/dedupe, download watcher, CLI, the panel service, Fusion insert logic and the add-in's palette and HTTP bridge against a fake Fusion API, and the panel's JavaScript.
- `tests/test_install.py`: installer linking, backups and uninstall in a temporary home folder.

## Live checks (macOS with Fusion and KiCad)

These need the real applications and are run by hand. See the latest results in the pull request or release notes.

1. `python3 install.py`, restart Fusion, both add-ins start and their toolbar buttons appear.
2. `kicad-fusion-sync status` finds `kicad-cli` and the add-in.
3. Import a KiCad board, move a part in Fusion, `push --dry-run` shows it, `push --ref` writes it, `rollback` restores the file.
4. Move a footprint in KiCad, save, the panel shows the incoming change, **Receive** moves the Fusion occurrence.
5. `fusion-parts add C2040 --insert` downloads the model and inserts it into the open design.
6. Add a GrabCAD and a TraceParts part from the panel (after signing in once).
7. **Save to cloud** creates the design in the cloud project, and **Insert** then uses the cloud reference.
8. Move a linked project folder (with its `.fusion-sync`), open the Fusion document: the panel shows **pcb file not found**; **Locate PCB…** restores the link, and picking a different board is refused.
9. Save a multi-megabyte board in KiCad: Fusion stays responsive until the panel opens with the changes.
10. Move a footprint that has no 3D model in KiCad and **Receive** everything: it succeeds and the row disappears.
11. Delete a linked component in Fusion, **Check for changes**, then **Rebuild geometry from KiCad**: the component comes back.
12. With a document that already holds a board, **Import PCB…** is refused immediately; switching to an unrelated document resets the panel.

Checks 8 to 12 cover changes that have so far only been verified by the automated tests.
