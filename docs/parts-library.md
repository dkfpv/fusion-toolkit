# Parts Library: user guide

The Parts Library add-in keeps the 3D models you use (connectors, ICs, fasteners, modules, your own brackets) in a folder on your computer, with their manufacturer, MPN, size, source and a preview picture, and puts them into any Fusion design in one click. Parts come from LCSC/JLCPCB part numbers, GrabCAD, TraceParts, direct links or files you already have.

Contents: [The panel](#the-panel) · [Libraries](#libraries-shared-and-per-project) · [Adding parts](#adding-parts) · [Sign-in sites](#downloading-from-sites-that-need-a-sign-in) · [Finding parts](#finding-parts) · [Part actions](#part-actions) · [Bill of materials](#bill-of-materials-where-every-part-came-from) · [Fusion cloud](#fusion-cloud) · [Previews](#previews) · [Settings](#settings) · [Library folder](#library-folder) · [Command line](#command-line) · [Compared with Fusion's own part sources](#compared-with-fusions-own-part-sources) · [Troubleshooting](#troubleshooting)

## The panel

Open it from **Utilities → Add-Ins → Parts Library**. From top to bottom:

1. **Library bar**: which library this design uses (*Shared library* or a project's library), the design's project, and the library folder as a link (click it to show the folder in Finder). **Export BOM…** saves the design's bill of materials; **Change…** picks another library for this project.
2. **Add a part**: paste a part number or link, or **Choose files…**; optional name and category; **Insert into current design** and **Also save to Fusion cloud**; a status line that shows progress, questions (sign in, captcha) and results.
3. **Library**: search box, category filter, and the parts with their tags, size, preview and buttons.
4. **Settings and sign-in** (folded): site sign-ins, the shared library folder, the Fusion cloud project, how GrabCAD/TraceParts downloads work, and **Make missing previews**.

The panel follows the active design: switch to a design from another project and it shows that project's library.

## Libraries: shared and per project

- **Shared library**: one folder for everything that doesn't belong to a project, by default `Documents/Fusion Parts Library`. Change it under **Settings → Shared library folder → Change…**. Unsaved designs always use it.
- **Project library**: a Fusion cloud project can have its own folder. The first time you open the panel on a design saved in a project without a library, it asks:
  - **Use shared library**: this project simply uses the shared folder;
  - **Choose folder…**: an existing folder, for example inside the project's Git repository or a Dropbox/iCloud folder you share with colleagues;
  - **New library…**: creates a *<Project> Parts* folder in a place you pick.

  You can change it any time with **Change…** in the library bar.
- While a project library is active, **new parts go into it**. The list shows the project's parts first, then the shared library's parts tagged **shared**. Shared parts can be inserted directly, or copied into the project with **Copy to project** (useful to make a project self-contained, e.g. for a repository). A model the project already has is never copied twice.
- **Sharing parts between projects**: point several projects at the same folder (**Change… → Choose folder…**), or keep common parts in the shared library and copy in what a project needs.
- **Where the choice is stored**: on this computer, in `~/.fusion-toolkit/config.json` (`project_libraries`: Fusion project id → name and folder), because folders differ between computers. Each library folder has a `library.json` with its display name, so colleagues who choose the same synced folder see the same name. Each person picks the folder once on their own computer.

## Adding parts

Paste one of these into **Add a part** and click **Add part** (or press Enter). A hint under the box says what will happen before you click.

| You paste | What happens |
|---|---|
| `C2040`, `c165948`, an lcsc.com / jlcpcb.com product link | The part is looked up on EasyEDA (the library behind LCSC/JLCPCB). Its STEP model is downloaded, and name, manufacturer, MPN, package, datasheet link and supplier link are filled in. Parts without a 3D model on EasyEDA are reported as such. |
| A grabcad.com or traceparts.com link (also 3dcontentcentral.com, snapeda.com, ultralibrarian.com) | The part page opens in the download window and the download is triggered (see [sign-in sites](#downloading-from-sites-that-need-a-sign-in)). GrabCAD parts are named after their page title; TraceParts parts after their part number, with the full title as description. |
| Any other link | If it points to a file (`.step`, `.zip`, …) it is downloaded directly; if it's a web page it is treated like the sites above. |
| `latest` | The newest CAD or ZIP file in `~/Downloads`. |
| A file or folder path | Copied into the library. |

**Files you already have**: **Choose files…** opens a file dialog for STEP/STP, IGES, Fusion `.f3d`, SAT/SMT, STL and ZIP files. Select several (⌘-click or ⌘A) to add one part per file; the category you set applies to all of them, a typed name only when you add a single file. The message lists what was added, what was already in the library and anything that could not be read.

Options:

- **Name**: leave empty to use the source's name (LCSC title, GrabCAD page title, TraceParts part number or the file name).
- **Category**: type a new one or pick an existing one (connectors, fasteners, …). It decides the subfolder.
- **Insert into current design** (on by default): the part is placed at the origin and the Move tool opens so you can drag it into place.
- **Also save to Fusion cloud**: see [Fusion cloud](#fusion-cloud).

ZIP archives are unpacked safely (no paths outside the archive, max 1 GB, nested ZIPs from TraceParts are opened). The best model is chosen in this order: STEP, F3D, IGES, SAT/SMT, STL, others; the other models, images and datasheets in the archive are kept in the part's `files/` folder.

**Duplicates**: if exactly the same model file is already in the library, nothing is added and the panel says "Already in the library: …" (the existing part is still inserted if you asked for that). Duplicates are recognised by the file's content, not its name or part number.

## Downloading from sites that need a sign-in

Two modes, chosen in **Settings → GrabCAD / TraceParts downloads** (or `fusion-parts settings --browser-mode`):

- **Download window** (default). A separate Chrome window with its own profile (`~/.fusion-toolkit/chrome-profile`, remote control on `127.0.0.1` only). Sign in to GrabCAD/TraceParts once in that window; the sign-in is remembered. The add-in opens the part page in a background tab, clicks the site's download control and waits for the file. Your everyday Chrome profile is not touched. Works with Chrome, Chromium, Brave or Edge.
- **My normal browser**. The page opens in your default browser and the add-in watches `~/Downloads` for the new file; you click Download yourself. Use this if you don't have Chrome or a site blocks automation.

In the download window the add-in also handles these, and tells you in the panel:

- **Not signed in**: the window comes to the front on the site's sign-in page. Sign in; the part is then opened and downloaded (the wait restarts and allows at least 5 minutes). You can also sign in ahead of time with the site buttons under **Settings and sign-in**.
- **Captcha** (TraceParts sometimes shows one above the format list): the window comes to the front and the panel asks you to solve it. The add-in never fills it in; the download continues once the site enables its download button.
- **TraceParts limits** on free accounts: a few CAD downloads a day from "limited catalogs" (6 at the time of writing, renewed every 24 hours), and some catalogs (many DIN/ISO/GB standard parts) offer CAD files only on the paid PRO plan. When the limit is used up, or the part's STEP formats are locked, the download stops at once and the panel says why. Each TraceParts request counts against the limit, so the add-in requests a file once and waits for TraceParts to prepare it.
- **Closed window or tab**: the download stops and the panel says so; add the part again to retry.

Respect each site's terms: models from GrabCAD/TraceParts are for your own use and usually can't be redistributed, so think before committing a library full of them to a public repository.

## Finding parts

- **Search** matches every word you type against name, id, MPN, manufacturer, package, category, supplier and source tag (try `usb c`, `rp2040`, `local`).
- **Category filter** next to the search box: *All categories* or one category, with the number of parts in each. It combines with the search.
- **Tags** after each name: where the part came from (*LCSC*, *GrabCAD*, *TraceParts*, *Link*, *Local*), **shared** for shared-library parts shown in a project, **cloud** once saved to the Fusion cloud.
- **Details line**: category, MPN (or id), manufacturer, package, size in mm.
- **Preview** on the right: a picture rendered from the part's model ([Previews](#previews)).

## Part actions

| Button | What it does |
|---|---|
| **Insert** | Imports the model as a new component at the origin of the active design and opens the Move tool. Part-only designs are switched to hybrid so they can hold components. The component gets the MPN as part number and the name as description (shown in Fusion's BOM). Parts saved to the cloud are inserted by reference. |
| **Copy to project** | (shared parts, when the design's project has its own library) Copies the part with all its files into the project library. |
| **Open** | Opens the model as a new design on its own. |
| **Show file** | Shows the model file in Finder. |
| **Save to cloud** | Saves the part as a Fusion design ([Fusion cloud](#fusion-cloud)); afterwards the part is tagged **cloud**. |
| **Remove** | Click twice. Moves the part's folder to the library's `.trash` folder; nothing is deleted. |

## Bill of materials: where every part came from

Parts inserted from Fusion's own catalogues arrive as plain geometry: the design no longer knows which catalogue page, part number or supplier they came from. Parts inserted from the Parts Library carry that with them, so a BOM can lead back to the source.

**On every inserted component** (as attributes in the group `FusionParts`, plus Fusion's own fields): the MPN as **Part Number** and the name as **Description** (both shown in Fusion's BOM), and the library part id, name, MPN, manufacturer, supplier, supplier page link, original source (LCSC number, GrabCAD/TraceParts page, download link or local file path), datasheet link, category and the library it came from. Moving or copying the component in Fusion keeps them.

**Export BOM…** in the library bar (or `fusion-parts bom --out bom.csv`) saves a CSV of the active design:

| Column | |
|---|---|
| Quantity | how many times the part is used (copies inserted separately count as one line) |
| Name, Part number (MPN), Manufacturer, Package | from the part |
| Supplier | LCSC, GrabCAD, TraceParts, *Local file*, *McMaster-Carr*, or *unknown source* |
| Source link | the supplier's page for the part, to check or order it again |
| Original source | exactly what it was added from (link or file path) |
| Datasheet, Category | from the part |
| Library part id, Fusion component | to find it in the library and in the design |

Lines are sorted: library parts, then catalogue parts, then components of unknown origin, so the gaps are easy to see. Library parts are one line each, however many times or ways they were placed (a part inserted twice, or opened as the design itself). McMaster-Carr inserts are recognised by their part number (Fusion names the component after it) and get a link to their McMaster-Carr page. Other components with geometry, such as your own sketches and bodies or other catalogues' inserts, are listed as *unknown source*. For parts inserted before this was added, the missing details are taken from the library by their part id.

`fusion-parts bom` without `--out` prints the same as a table; `--json` gives the rows.

## Fusion cloud

**Also save to Fusion cloud** (or **Save to cloud** on a part) saves the part as its own Fusion design, one folder per category, and **Insert** then places it by reference, so every design uses the same cloud part and colleagues in the hub can use it too. Where it goes is set under **Settings → Fusion cloud project**:

- **Current design's project** (default): the project of the design you are working in, in a *Parts Library* folder. The design has to be saved in a project first.
- **An existing project** picked from the list of your hub's projects.

Projects are never created automatically, so a typo cannot make a new one. On a personal licence, keep in mind that cloud designs count towards Fusion's limit of active (editable) documents; parts that stay in the local library don't.

## Previews

Each part gets a `preview.png` in its folder. It is rendered from the part's own model, not taken from a website: Fusion opens the model in a temporary design (closed again without saving), its faces are turned into triangles with their colours, and a small renderer in `fusion_parts/preview.py` draws an isometric view like Fusion's home view. This takes a second or two right after a part is added (also from `fusion-parts add` while the add-in runs). For parts added earlier, from the command line without Fusion, or before this feature existed, use **Settings → Make missing previews**. STL parts are rendered straight from the file, without Fusion. Fusion `.f3d` parts also get their size from this step, since it can't be read from the file directly.

## Settings

| Setting | Where | Meaning |
|---|---|---|
| Sign in | Settings and sign-in → site buttons | Opens the site's sign-in page in the download window; the sign-in is remembered. |
| Shared library folder | Settings → Change… (the path is a link to the folder) | The library for designs without a project library. |
| Project library | Library bar → Change… | This design's project's library (see [Libraries](#libraries-shared-and-per-project)). |
| Fusion cloud project | Settings → list | *Current design's project* or an existing project. |
| GrabCAD / TraceParts downloads | Settings → list | Download window (automatic) or your normal browser (manual). |
| Make missing previews | Settings → button | Renders previews for parts in this design's libraries that don't have one. |

Everything is stored in `~/.fusion-toolkit/config.json` (`library_path`, `cloud_project` (empty = the current design's project), `browser_mode`, `download_timeout_s`, `project_libraries`). `FUSION_PARTS_LIBRARY=/path` overrides the library folder for one session.

## Library folder

```
Fusion Parts Library/
  library.json            display name of the library
  connectors/
    USB-C receptacle 16P/
      USB-C_receptacle_16P.step
      part.json
      preview.png
      files/datasheet.pdf
  fasteners/…
  index.csv               one row per part, for spreadsheets
  .trash/                 removed parts end up here
```

`part.json` fields: `id`, `name`, `category`, `manufacturer`, `mpn`, `package`, `description`, `supplier`, `supplier_url`, `datasheet`, `tags`, `source`, `model`, `model_sha256`, `size_mm` (approximate bounding box), `files`, `added_at`, and `fusion_cloud` once saved to the cloud. You can edit these files by hand; run `fusion-parts reindex` afterwards to refresh `index.csv` (it also measures every model again). The library is a plain folder: put it in a synced folder or a Git repository to share it.

## Command line

The same library from a terminal (and for AI assistants, see `skills/`):

```sh
fusion-parts add C2040 --category semiconductors --insert   # --insert needs the add-in running
fusion-parts add ~/Downloads/bracket.step --name "Bracket"
fusion-parts list usb c
fusion-parts edit C2040 --name "RP2040 MCU" --category semiconductors
fusion-parts remove C2040                                   # to .trash
fusion-parts projects                                       # project ↔ library links on this computer
fusion-parts --project "Robot Arm" list                     # work in a project's library
fusion-parts reindex                                        # after editing part.json by hand
fusion-parts settings --cloud-project ""                    # "" = the current design's project
fusion-parts bom --out bom.csv                              # BOM of the active design, with sources
```

## Compared with Fusion's own part sources

Fusion already offers ready-made parts: McMaster-Carr components (**Insert → Insert McMaster-Carr Component**), the TraceParts and parts4cad (CADENAS) catalogues that ship as built-in add-ins, the Electronics libraries for PCB footprints and packages, and your own designs in the Data Panel, which can be inserted into other designs. The Parts Library doesn't replace those; it adds:

| | Fusion's own sources | Parts Library |
|---|---|---|
| **Traceability in the BOM** | Inserted parts are plain geometry: the catalogue page, part number and supplier are not kept | Every inserted component carries its supplier, source link, MPN, manufacturer and datasheet; **Export BOM…** lists them with quantities, so you can go back to the source to check or reorder. McMaster-Carr inserts are recognised and linked too. |
| **Electronics parts by LCSC/JLCPCB number** | Not available | `C2040` brings the model plus manufacturer, MPN, package and datasheet; the numbers match what JLCPCB assembles from your KiCad BOM. |
| **GrabCAD community models** | Not built in: download, unzip and import by hand | Paste the link; the download, unzip and import are done for you. |
| **Files you already have** | Upload or import each one, as a new cloud design or into the current design | **Choose files…**: many at once, kept with metadata and a preview, inserted again in one click. |
| **Where parts live** | In the Fusion cloud, per hub and project | A plain folder on your computer: works offline and with unsaved designs, can live in Git/Dropbox/iCloud, readable without Fusion (`part.json`, `index.csv`). Saving to the cloud is optional. |
| **Your own catalogue** | Per-supplier catalogues; your own parts are scattered across projects | One searchable list of the parts you actually use, across suppliers: search by MPN/manufacturer/package, filter by category, see source and size at a glance. |
| **Per-project parts** | Organised by cloud project and folder | A library per project, plus a shared library, with **Copy to project**; switches automatically with the active design. |
| **Duplicates** | Not detected | The same model is never stored twice, even from different sources. |
| **Personal licence** | Every saved design counts towards the 10 editable documents | Local parts don't count; only parts you save to the cloud do. |
| **Automation** | Fusion API only | `fusion-parts` command line and Claude/Codex skills: bulk imports, tidying, scripted BOM-driven libraries. |

Where Fusion's own sources are the better choice: McMaster-Carr and the built-in catalogues are curated, configurable (sizes and options) and integrated with Fusion's cloud, and Fusion-native designs carry joints and parameters that a STEP import does not. Use the Parts Library for everything those catalogues don't have (electronics by LCSC number, community models, vendor STEP files you collect) and to keep the parts of a project together.

## Troubleshooting

- **The panel says "Open this panel inside Autodesk Fusion"**: you opened `panel.html` in a normal browser, or the add-in isn't running. In Fusion: Utilities → Add-Ins → Scripts and Add-Ins, run *FusionPartsLibrary*, then open **Parts Library** again.
- **Nothing downloads from GrabCAD/TraceParts**: look at the download window; sign in, solve the captcha or finish the download there. The panel tells you when the TraceParts daily limit is used up or the part is PRO-only.
- **No preview**: **Settings → Make missing previews**; previews need the add-in (Fusion tessellates the model). Models Fusion can't open don't get one.
- **"Save this design to a Fusion project first"** when saving to the cloud: with *Current design's project*, the design must be saved in a project. Save it, or pick a project in Settings.
- **A project shows the shared library**: the design isn't saved yet, or the project uses the shared library. Use **Change…** in the library bar.
- **`fusion-parts status`** checks the library folder, the add-in and the download browser.
