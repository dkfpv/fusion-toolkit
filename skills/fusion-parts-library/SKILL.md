---
name: fusion-parts-library
description: Find, download, organise and insert 3D parts for Autodesk Fusion with the fusion-parts CLI - LCSC/JLCPCB part numbers, GrabCAD, TraceParts, direct links or local STEP/ZIP files go into a local library folder with metadata. Use when the user wants a 3D model of a component, wants to insert a part into Fusion, or asks to tidy, rename, categorise or deduplicate their parts library.
---

# Fusion parts library

The library is a plain folder (the shared library, default `~/Documents/Fusion Parts Library`; a Fusion project can have its own, see `fusion-parts projects` and use `--project "Name"` before the subcommand to work in it): one folder per part under its category, holding the model, `part.json` and a `files/` folder with datasheets or alternative formats. `index.csv` at the root lists everything. The `fusion-parts` command (in `~/.local/bin`, or `bin/fusion-parts` in the fusion-toolkit repo) manages it; use `--json` before the subcommand when you need to parse output.

## Adding parts

```sh
fusion-parts add C2040 --category semiconductors          # LCSC/JLC number or product link: model + MPN + manufacturer
fusion-parts add https://grabcad.com/library/... --name "M3 standoff 10mm" --category fasteners
fusion-parts add https://www.traceparts.com/... --category connectors
fusion-parts add ~/Downloads/model.zip --name "..."       # or a .step/.stp/.iges/.f3d/.stl file
fusion-parts add latest                                    # newest CAD/ZIP in ~/Downloads
```

Add `--insert` to drop it into the active Fusion design (from the library you named with `--project`/`--library`), `--cloud` to also save it to the Fusion cloud project. GrabCAD/TraceParts open a browser window; if the user has not signed in yet run `fusion-parts login grabcad` (or `traceparts`) and let them sign in once. If a site's button isn't found, the user finishes the download in that window and the command picks it up. A model identical to one already in the library is reported as a duplicate instead of being added twice.

## Finding and inserting

```sh
fusion-parts list                      # everything
fusion-parts list usb c receptacle     # all words must match name/MPN/manufacturer/package/category/tags
fusion-parts show C2040
fusion-parts insert C2040              # into the active Fusion design (needs the FusionPartsLibrary add-in running)
fusion-parts open C2040                # as a new Fusion design
fusion-parts bom --out bom.csv         # BOM of the active design: quantities, supplier, source link, MPN, datasheet
```

## Organising

```sh
fusion-parts edit ID --name "..." --category connectors --mpn ... --manufacturer ... --package ... --tags "usb,smd"
fusion-parts remove ID                 # moves the folder to <library>/.trash, never deletes
fusion-parts reindex                   # rebuild index.csv after manual edits
fusion-parts inspect FILE.step         # size in mm and product names inside a STEP/STL
```

When asked to tidy the library: list it as JSON, propose the changes (consistent names like "USB-C receptacle 16P", categories from `fusion-parts settings`/existing ones, missing MPN/manufacturer filled from the part name, `size_mm`, or the supplier page), show the plan, then apply with `edit`. Changing name or category moves the part folder; Fusion designs that already contain the part are not affected. Never delete part folders directly; use `remove`.
