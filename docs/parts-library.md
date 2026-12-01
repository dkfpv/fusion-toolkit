# Parts Library

## Sources

| You paste | What happens |
|---|---|
| `C2040`, `c165948`, an lcsc.com / jlcpcb.com product link | The part is looked up on EasyEDA (the library behind LCSC/JLCPCB). Its STEP model is downloaded, and name, manufacturer, MPN, package, datasheet link and supplier link are filled in. Parts without a 3D model on EasyEDA are reported as such. |
| A grabcad.com, traceparts.com, 3dcontentcentral.com, snapeda.com or ultralibrarian.com link | The page opens in a browser and the download is triggered (see below). |
| Any other link | If it points to a file (`.step`, `.zip`, …) it is downloaded directly; if it's a web page it is treated like the sites above. |
| `latest` | The newest CAD or ZIP file in `~/Downloads`. |
| A file or folder path, or **Choose files…** in the panel (several at once: one part each) | Copied into the library. STEP, IGES, Fusion `.f3d`, SAT/SMT, STL and ZIP files. The part's tag in the list says *Local*. |

ZIP archives are unpacked safely (no paths outside the archive, max 1 GB, nested ZIPs from TraceParts are opened). The best model is chosen in this order: STEP, F3D, IGES, SAT/SMT, STL, others. Datasheets and other formats are kept in the part's `files/` folder.

If the exact same model file is already in the library you get the existing part back instead of a duplicate.

## Downloading from sites that need a sign-in

Two modes, chosen in **Settings and sign-in** (or `fusion-parts settings --browser-mode`):

- **Dedicated Chrome window** (default). A separate Chrome profile in `~/.fusion-toolkit/chrome-profile` is started with remote control enabled on `127.0.0.1` only. Sign in to GrabCAD/TraceParts once in that window; cookies persist. The add-in opens the part page, clicks the most likely *Download* button and waits for the file. Your everyday Chrome profile is not touched. Works with Chrome, Chromium, Brave or Edge.
- **My normal browser**. The page opens in your default browser and the add-in watches `~/Downloads` for the new file. Use this if you don't have Chrome or a site blocks automation.

Either way, if a site asks you to choose a format (pick STEP), accept a licence or sign in, do it in the window: the add-in just waits (3 minutes by default) for a finished `.step`/`.zip`/… file.

In the dedicated window the add-in also handles these for you:

- **Not signed in**: the part page shows a *Sign in* button, so the window comes to the front on the site's sign-in page and the panel asks you to sign in. The part is opened and downloaded once you are through (the wait restarts and allows at least 5 minutes).
- **Captcha** (TraceParts sometimes shows one above the format list): the window comes to the front and the panel asks you to solve it. The add-in never fills it in; the download continues once the site enables its download button.
- **TraceParts limits** on free accounts: a few CAD downloads a day from "limited catalogs" (6 at the time of writing, renewed every 24 hours), and some catalogs (many DIN/ISO/GB standard parts) offer CAD files only on the paid PRO plan. When the limit is used up, or every STEP format is locked, the download stops at once and the panel says so; it does not wait or retry. Each TraceParts download request counts, so the add-in requests a file only once and then waits for TraceParts to prepare it.

Respect each site's terms: models from GrabCAD/TraceParts are for your own use and usually can't be redistributed, so think before committing a library full of them to a public repository.

## Previews

Each part gets a `preview.png` in its folder, shown on the right of the library list. It is rendered from the part's own model, not taken from a website: Fusion opens the model in a temporary design (closed again without saving), its faces are turned into triangles with their colours, and a small renderer in `fusion_parts/preview.py` draws an isometric view like Fusion's home view. This happens right after a part is added (also from `fusion-parts add` while the add-in runs); for parts added earlier or without Fusion, use **Settings → Make missing previews**. STL parts are rendered straight from the file, without Fusion.

## Fusion cloud

**Also save to Fusion cloud** (or **Save to cloud** on a part) saves the part as its own Fusion design, one folder per category, and **Insert** then places it by reference. Where it goes is set under **Settings → Fusion cloud project**: *Current design's project* (default) puts it in the project of the design you are working in, in a *Parts Library* folder; or pick one of the hub's existing projects from the list. Projects are never created automatically, so a typo cannot make a new one.

## Project libraries

Each Fusion cloud project can have its own library folder; everything else uses the **shared library** (the folder under *Settings and sign-in*, default `Documents/Fusion Parts Library`).

- The first time you open the panel on a design from a project without a library, it offers **Use shared library**, **Choose folder…** (any existing folder, e.g. inside the project's Git repository or a synced Dropbox/iCloud folder) or **New library…** (creates *<Project> Parts* in a folder you pick). After that the panel switches automatically when you open a design from that project, and **Change…** in the library bar picks another one.
- While a project library is active, new parts go into it. The list shows the project's parts first, then the shared library's parts tagged *shared*; those can be inserted directly or copied in with **Copy to project** (a model the project already has is not copied twice). Several projects can point at the same folder to share one library.
- The link between a project and a folder is kept on this computer, in `~/.fusion-toolkit/config.json` (`project_libraries`: project id → name and folder), because folders differ between computers. A library folder carries a `library.json` with its display name, so teammates who pick the same synced folder see the same name.
- Unsaved designs have no project yet and use the shared library.
- Command line: `fusion-parts projects` lists the links; `fusion-parts --project "Robot Arm" add C2040` (or `list`, `insert`, …) uses that project's library.

## Library folder

```
Fusion Parts Library/
  connectors/
    USB-C receptacle 16P/
      USB-C_receptacle_16P.step
      part.json
      files/datasheet.pdf
  fasteners/…
  index.csv
  .trash/               removed parts end up here
```

`part.json` fields: `id`, `name`, `category`, `manufacturer`, `mpn`, `package`, `description`, `supplier`, `supplier_url`, `datasheet`, `tags`, `source`, `model`, `model_sha256`, `size_mm` (approximate bounding box), `files`, `added_at`, and `fusion_cloud` once saved to the cloud. You can edit these files by hand; run `fusion-parts reindex` afterwards to refresh `index.csv`.

Settings live in `~/.fusion-toolkit/config.json` (`library_path`, `cloud_project` (empty = the current design's project), `browser_mode`, `download_timeout_s`, `project_libraries`). `FUSION_PARTS_LIBRARY=/path` overrides the library folder for one session.

## Inserting into Fusion

**Insert** imports the model as a new component at the origin of the active design and starts the Move tool on it. Part-only designs are switched to hybrid so they can contain components (Fusion asks for this too). The component gets the MPN as its part number and the name as its description, which shows up in Fusion's BOM. If the part was saved to the Fusion cloud, it is inserted by reference from there, otherwise from the local file.
