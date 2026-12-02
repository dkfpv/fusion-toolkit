# Fusion toolkit

Two add-ins for **Autodesk Fusion** that work with any project, need no programming and no AI:

1. **KiCad ↔ Fusion sync.** Bring a KiCad board into Fusion as a 3D assembly, then keep the two in step: move a connector or change the board outline on either side, review what changed, and send or receive just the changes you pick. Every change to the PCB file is snapshotted so it can be rolled back.
2. **Parts Library.** Paste an LCSC/JLCPCB part number (`C2040`), a GrabCAD or TraceParts link, a link to a STEP file, or pick a file, and the part is downloaded into a library folder on your computer with its manufacturer, MPN and size, then inserted into your design. Next time it's one click from the library list.

Optional extras: command-line tools (`kicad-fusion-sync`, `fusion-parts`) and two Claude skills, so an AI assistant can drive the same tools, for example to tidy and categorise your parts library. Nothing depends on them.

## Requirements

Everything is Python standard library: there is nothing to `pip install`. The add-ins run inside Fusion's own Python; the command-line tools and the installer use the system's Python 3.

| Dependency | Needed for | Required? |
|---|---|---|
| [Autodesk Fusion](https://www.autodesk.com/products/fusion-360) (personal or paid licence, signed in) | both add-ins | yes |
| Python 3.9 or newer | `install.py`, the `fusion-parts` / `kicad-fusion-sync` commands | yes (macOS: comes with the Command Line Tools) |
| [KiCad](https://www.kicad.org/download/) 10 or newer (`kicad-cli`) | KiCad ↔ Fusion sync | only for the sync |
| Google Chrome, Chromium, Brave or Edge | automatic GrabCAD / TraceParts downloads (a dedicated window with its own profile) | optional: without it, the download opens in your normal browser and you click Download yourself |
| Free GrabCAD / TraceParts accounts | downloading from those sites (sign in once in the download window) | only for those sites |
| Git | cloning the repository (or use **Download ZIP**) | optional |
| Node.js 18 or newer | the panel's JavaScript test (`node tests/parts/panel.test.js`) | development only |
| Claude Code or Codex | the optional AI-assistant skills | optional |

Internet access is needed to download parts (EasyEDA/LCSC, GrabCAD, TraceParts) and for Fusion's cloud features.

macOS, with [Homebrew](https://brew.sh):

```sh
xcode-select --install                 # Python 3 and Git (Command Line Tools); skip if already installed
brew install --cask autodesk-fusion    # Fusion (or download it from autodesk.com)
brew install --cask kicad              # KiCad 10+, only for the PCB sync
brew install --cask google-chrome      # optional: automatic GrabCAD/TraceParts downloads
brew install node                      # development only: the panel test
```

Check what is found:

```sh
python3 --version                                       # 3.9 or newer
/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli version
```

Windows (Parts Library only; the KiCad sync is macOS-only for now), with winget:

```powershell
winget install Python.Python.3.12
winget install Google.Chrome      # optional
winget install Git.Git            # optional
winget install OpenJS.NodeJS.LTS  # development only
```

Install Fusion from autodesk.com.

## Install (macOS)

The requirements above, then:

1. Download this repository (green **Code** button → **Download ZIP**, or `git clone`) and put the folder somewhere permanent, for example `Documents/fusion-toolkit`. The add-ins run from this folder.
2. Double-click **`Install.command`**. If macOS says it can't be opened, right-click it → **Open** → **Open**.
3. Restart Fusion. In **Utilities → Add-Ins**, you'll now see **Parts Library** and the **KiCad: …** buttons. If they don't appear, open **Utilities → Add-Ins → Scripts and Add-Ins**, select **FusionPartsLibrary** and **KiCadFusionSync**, click **Run**, and tick **Run on Startup**.

To remove: double-click **`Uninstall.command`**. Your parts library and PCB snapshots stay.

Windows: the Parts Library add-in works (run `python install.py --only parts`); the KiCad sync has only been used on macOS.

## Using the Parts Library

Open **Utilities → Add-Ins → Parts Library**.

- **Add a part**: paste one of these into the box, optionally give it a name and category, and click **Add part**:
  - an LCSC/JLCPCB number like `C2040` or a product link: the 3D model, MPN, manufacturer and package come from EasyEDA;
  - a **GrabCAD** or **TraceParts** link: a browser window opens and the download is clicked for you. The first time, sign in under **Settings and sign-in**; the sign-in is remembered. If the site asks you to pick a format or accept something, do it in that window; the panel waits for the file;
  - a direct link to a `.step`/`.zip` file, or `latest` (newest CAD file in your Downloads);
  - files already on your computer: **Choose files…** takes STEP, IGES, Fusion `.f3d`, SAT/SMT, STL or ZIP files; pick several to add one part each (or paste a file path into the box).
- **Insert into current design** (on by default) puts the part at the origin and opens the Move tool so you can drag it into place.
- **Also save to Fusion cloud** stores it as a Fusion design in the cloud (by default in the current design's project, in a *Parts Library* folder; or an existing project picked in Settings), so it can be inserted by reference and shared with your team.
- The **Library** list has search, a category filter, a tag showing where each part came from (*LCSC*, *GrabCAD*, *TraceParts*, *Link* or *Local*), a preview picture of each part (rendered from its own 3D model when it is added; **Settings → Make missing previews** for older parts), **Insert**, **Open** (as its own design), **Show file**, **Save to cloud** and **Remove** (moves the part to a `.trash` folder).

The library is a normal folder (default `Documents/Fusion Parts Library`, change it in Settings): one folder per part with the model, a `part.json` and any datasheets, plus an `index.csv` you can open in a spreadsheet. Put it in iCloud/Dropbox/git to share it.

Each Fusion project can also have its own library: the first time you open the panel on a design from a project, choose **Use shared library**, **Choose folder…** or **New library…**. The panel then switches library when you switch projects, lists the shared parts too, and **Copy to project** brings one in.

Every inserted part remembers where it came from (supplier, source link, MPN, datasheet), and **Export BOM…** saves the design's bill of materials with those sources, so you can go back to them to check or reorder.

**User guide** (every button and setting, libraries, sign-in sites, the BOM, troubleshooting, and how this compares with Fusion's own McMaster-Carr/TraceParts catalogues): [docs/parts-library.md](docs/parts-library.md).

## Using the KiCad sync

1. Save your board in KiCad. In Fusion, open or create the design that should hold the board, then **Utilities → Add-Ins → KiCad: Import & Link PCB…** and pick the `.kicad_pcb`.
2. Keep working. When you save the PCB in KiCad, the **KiCad: Sync Panel** opens and lists the incoming changes. When you move components or edit the board outline sketch in Fusion, **Check for changes** lists them as outgoing.
3. Tick what you want and click **Receive selected changes** (KiCad → Fusion) or **Send selected changes** (Fusion → KiCad). If both sides changed the same part you choose which one wins.
4. After sending, reload the board in KiCad (File → Revert) and run DRC.

New or deleted footprints and changed 3D models need **Geometry and recovery → Rebuild geometry from KiCad**. **Rollback PCB** restores the file from before the last send. If you move the project folder, the panel offers **Locate PCB…**.

Guides: [user guide and limits](docs/kicad-sync/README.md) · [project setups (enclosures, git, teams)](docs/kicad-sync/WORKFLOWS.md) · [troubleshooting](docs/kicad-sync/TROUBLESHOOTING.md) · [known issues](docs/kicad-sync/KNOWN-ISSUES.md). All documentation: [docs/](docs/README.md).

## Command line and AI assistants (optional)

`install.py` links two commands into `~/.local/bin`:

```sh
fusion-parts add C2040 --category semiconductors --insert
fusion-parts list usb
fusion-parts edit C2040 --name "RP2040 MCU"
fusion-parts bom --out bom.csv
kicad-fusion-sync diff ~/boards/main/main.kicad_pcb
kicad-fusion-sync push ~/boards/main/main.kicad_pcb --dry-run
```

Run `python3 install.py --skills` to also link the skills in [`skills/`](skills) into `~/.claude/skills` (Claude Code) or `--codex` for `~/.codex/skills`. They teach an assistant to use these commands safely: preview before syncing, never delete parts, ask before resolving conflicts.

## What's in the repository

```
addins/KiCadFusionSync/     Fusion add-in: KiCad sync panel and bridge (port 18766)
addins/FusionPartsLibrary/  Fusion add-in: Parts Library panel and bridge (port 18768)
addins/FusionToolkitDev/    optional developer helper: reload add-ins from the command line (port 18770)
kicad_fusion_sync/          KiCad parsing, three-way diff, safe PCB writes, snapshots
fusion_parts/               downloads (EasyEDA, browser, links), library folder, Fusion insert
fusion_dev/                 `fusion-dev`: reload any add-in or relaunch Fusion after editing it
bin/                        command-line entry points
skills/                     optional Claude skills
tests/                      automated tests (python3 -m unittest discover -s tests -t .)
```

Everything is Python standard library: no `pip install`. The bridges listen only on `127.0.0.1` and refuse requests from web pages.

## Licence

[MIT](LICENSE).

## Development

No packages to install (see [Requirements](#requirements); Node.js only for the panel test):

```sh
python3 -m unittest discover -s tests -t .
node tests/parts/panel.test.js
```

Fusion-side code is tested against a small fake of the Fusion API; the real-Fusion checks are listed in [docs/testing.md](docs/testing.md). Code layout and the rules the sync code keeps: [CONTRIBUTING.md](CONTRIBUTING.md). Changes per version: [CHANGELOG.md](CHANGELOG.md).

### Reloading add-ins after a change

Fusion keeps add-ins loaded, so edits normally mean clicking Stop and Run in Scripts and Add-Ins. Install the
developer helper once and do it from the terminal instead. It works for any add-in, not just these two:

```sh
python3 install.py --dev     # links the FusionToolkitDev add-in and the fusion-dev command
fusion-dev relaunch          # once, so Fusion starts the helper (or Run it in Scripts and Add-Ins)
```

Then, after each edit:

```sh
fusion-dev reload                        # restart this repo's add-ins with the current code
fusion-dev reload parts                  # or just one: parts, kicad
fusion-dev reload MyAddIn                # any add-in Fusion lists, by name...
fusion-dev reload ~/dev/MyAddIn          # ...or by folder (when two add-ins share a name)
fusion-dev reload MyAddIn --package mylib  # also re-import code it loads from outside its folder
fusion-dev status                        # Fusion, running add-ins, unsaved designs (--all: every add-in)
fusion-dev relaunch                      # quit and reopen Fusion (needed after editing FusionToolkitDev.py)
```

`reload` stops every copy of the add-in Fusion runs, forgets the modules loaded from its folder (and any
`--package`), starts it again and waits until it is running. If Fusion isn't running it starts it. Python's and
Fusion's own modules are never touched. An add-in that doesn't clean up in its `stop()` (buttons, servers,
event handlers) can misbehave after a reload: that is a bug in the add-in.

`relaunch` refuses while a design has unsaved changes; `--force` quits anyway, and Fusion asks whether to save
each one: nothing is discarded without that answer. Add `--json` for scripts and AI assistants.
