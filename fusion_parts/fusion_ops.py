"""Operations that run inside Fusion, on its main thread (called by the FusionPartsLibrary add-in)."""
from __future__ import annotations

import json
import os
import shutil
import time
from typing import Any

from . import preview

try:
    import adsk.core
    import adsk.fusion
except ImportError:  # imported outside Fusion (tests, CLI)
    adsk = None  # type: ignore

ATTR_GROUP = "FusionParts"
_IMPORTABLE = {".step", ".stp", ".iges", ".igs", ".sat", ".smt", ".f3d"}


def _options(app: Any, path: str) -> Any:
    mgr = app.importManager
    ext = os.path.splitext(path)[1].lower()
    if ext in (".step", ".stp"):
        return mgr.createSTEPImportOptions(path)
    if ext in (".iges", ".igs"):
        return mgr.createIGESImportOptions(path)
    if ext == ".sat":
        return mgr.createSATImportOptions(path)
    if ext == ".smt":
        return mgr.createSMTImportOptions(path)
    if ext == ".f3d":
        return mgr.createFusionArchiveImportOptions(path)
    raise ValueError(f"Fusion cannot import {ext} files directly. Use a STEP version of the part.")


def _without_stray_xref(path: str, run: Any) -> Any:
    """Importing an .f3d makes Fusion write a copy of it into an _XRef_ folder beside the file (inside
    the part's library folder). The design keeps its own copy, so remove that folder afterwards, unless
    it was there before."""
    xref = os.path.join(os.path.dirname(path), "_XRef_")
    existed = os.path.exists(xref)
    try:
        return run()
    finally:
        if path.lower().endswith(".f3d") and not existed and os.path.isdir(xref):
            shutil.rmtree(xref, ignore_errors=True)


def _import_to_target(app: Any, path: str, target: Any) -> Any:
    return _without_stray_xref(path, lambda: app.importManager.importToTarget(_options(app, path), target))


def _active_design(app: Any) -> Any:
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        raise ValueError("Open or create a Fusion design first.")
    return design


# What an inserted component carries, so a design's BOM can lead back to where each part came from.
PROVENANCE_KEYS = ("id", "name", "mpn", "manufacturer", "supplier", "supplier_url", "source", "datasheet",
                   "category", "library")


def _stamp(component: Any, part: dict[str, Any]) -> None:
    """Part number (MPN) and description for Fusion's own BOM, plus the part's provenance as attributes."""
    number = str(part.get("mpn") or part.get("id") or "")
    for setter, value in (("partNumber", number), ("description", part.get("name") or "")):
        if value:
            try:
                setattr(component, setter, value)
            except Exception:
                pass
    values = dict(part)
    if part.get("folder") and not part.get("library"):
        values["library"] = os.path.dirname(os.path.dirname(str(part["folder"])))  # <library>/<category>/<part>
    for key in PROVENANCE_KEYS:
        if values.get(key):
            try:
                component.attributes.add(ATTR_GROUP, key, str(values[key]))
            except Exception:
                pass


def _attribute(entity: Any, key: str) -> str:
    try:
        found = entity.attributes.itemByName(ATTR_GROUP, key)
        return str(found.value) if found else ""
    except Exception:
        return ""


def design_bom(app: Any) -> dict[str, Any]:
    """The active design's parts, one row per component with its quantity and provenance.

    A component inserted from the library is one line (its own sub-components are not listed). Other
    components with geometry (McMaster-Carr or TraceParts inserts, your own parts) are listed with
    from_library False; assemblies without geometry of their own are walked through."""
    design = _active_design(app)
    rows: dict[str, dict[str, Any]] = {}

    def visit(occurrences: Any) -> None:
        for i in range(occurrences.count):
            occ = occurrences.item(i)
            comp = occ.component
            tagged = bool(_attribute(comp, "id"))
            if tagged or comp.bRepBodies.count or getattr(comp, "meshBodies", None) and comp.meshBodies.count:
                key = str(getattr(comp, "id", "") or comp.name)
                row = rows.get(key)
                if row is None:
                    row = rows[key] = {"component": comp.name, "part_number": comp.partNumber or "",
                                       "description": comp.description or "", "quantity": 0,
                                       "from_library": tagged}
                    for attr in PROVENANCE_KEYS:
                        row[attr] = _attribute(comp, attr)
                row["quantity"] += 1
                if tagged:
                    continue  # a library part is one BOM line; its internals are not separate parts
            visit(occ.childOccurrences)

    root = design.rootComponent
    if _attribute(root, "id"):  # a library part opened as its own design (Open in the panel)
        row = {"component": root.name, "part_number": root.partNumber or "", "description": root.description or "",
               "quantity": 1, "from_library": True}
        row.update({attr: _attribute(root, attr) for attr in PROVENANCE_KEYS})
        rows["<root>"] = row
    visit(root.occurrences)
    doc = getattr(app, "activeDocument", None)
    return {"ok": True, "design": getattr(doc, "name", "") or "", "rows": list(rows.values())}


def _allow_components(design: Any) -> bool:
    """Part-only designs cannot hold components; switch them to hybrid. Returns True if changed."""
    intents = getattr(adsk.fusion, "DesignIntentTypes", None)
    if intents and getattr(design, "designIntent", None) == intents.PartDesignIntentType:
        design.designIntent = intents.HybridDesignIntentType
        return True
    return False


def insert(app: Any, ui: Any, part: dict[str, Any], move: bool = True) -> dict[str, Any]:
    """Insert a library part into the active design as a new component at the origin."""
    design = _active_design(app)
    if design.snapshots.hasPendingSnapshot:
        design.snapshots.add()  # keep the user's unsaved moves; an import recomputes the timeline
    switched = _allow_components(design)
    root = design.rootComponent
    before = root.occurrences.count
    occurrence = None
    from_cloud = False

    cloud_id = ((part.get("fusion_cloud") or {}).get("data_file_id") or "").strip()
    if cloud_id:
        try:
            data_file = app.data.findFileById(cloud_id)
            if data_file:
                occurrence = root.occurrences.addByInsert(data_file, adsk.core.Matrix3D.create(), True)
                from_cloud = occurrence is not None
        except Exception:
            occurrence = None  # fall back to the local file

    if occurrence is None:
        path = part.get("model_path") or ""
        if not path or not os.path.isfile(path):
            raise FileNotFoundError(f"Model file missing for {part.get('name')}: {path}")
        if path.lower().endswith(".stl"):
            occurrence = root.occurrences.addNewComponent(adsk.core.Matrix3D.create())
            occurrence.component.meshBodies.add(path, adsk.fusion.MeshUnits.MillimeterMeshUnit)
        else:
            _import_to_target(app, path, root)
            if root.occurrences.count > before:
                occurrence = root.occurrences.item(root.occurrences.count - 1)
    if occurrence is None:
        raise RuntimeError("Fusion did not create a component for this part.")

    try:  # Fusion grounds the first component of a design, and Move then refuses to move it
        occurrence.isGroundToParent = False
    except Exception:
        pass
    component = occurrence.component
    try:
        component.name = str(part.get("name") or component.name)
    except Exception:
        pass
    _stamp(component, part)
    if move and ui is not None:
        try:  # hand the new part straight to the Move tool so it can be dragged into place
            ui.activeSelections.clear()
            ui.activeSelections.add(occurrence)
            ui.commandDefinitions.itemById("FusionMoveCommand").execute()
        except Exception:
            pass
    return {"ok": True, "component": component.name, "from_cloud": from_cloud,
            "switched_to_hybrid": switched,
            "message": f"Inserted {component.name}." + (" The design was switched to hybrid so it can hold components." if switched else "")}


def open_part(app: Any, part: dict[str, Any]) -> dict[str, Any]:
    path = part.get("model_path") or ""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Model file missing: {path}")
    doc = _without_stray_xref(path, lambda: app.importManager.importToNewDocument(_options(app, path)))
    try:
        design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
        if design:
            _stamp(design.rootComponent, part)
    except Exception:
        pass
    return {"ok": True, "message": f"Opened {part.get('name')} as a new design."}


CURRENT_PROJECT_FOLDER = "Parts Library"


def cloud_projects(app: Any) -> list[str]:
    """Names of the projects in the active hub (for the Settings list)."""
    projects = app.data.activeHub.dataProjects
    return sorted((projects.item(i).name for i in range(projects.count)), key=str.lower)


def _folder(app: Any, project_name: str, subfolder: str) -> tuple[Any, Any]:
    """The cloud folder for a part. No project name: the active design's project, in a "Parts Library"
    folder. A name: that existing project (never created here, so a typo cannot make a new one)."""
    if project_name.strip():
        projects = app.data.activeHub.dataProjects
        project = next((projects.item(i) for i in range(projects.count)
                        if projects.item(i).name.strip().lower() == project_name.strip().lower()), None)
        if project is None:
            raise ValueError(f"There is no Fusion project called \u201c{project_name}\u201d in this hub. "
                             "Pick one in Settings \u2192 Fusion cloud project.")
        path = subfolder
    else:
        doc = app.activeDocument
        data_file = doc.dataFile if doc and doc.isSaved else None
        project = data_file.parentProject if data_file else None
        if project is None:
            raise ValueError("Save this design to a Fusion project first: parts go to the cloud in the current "
                             "design's project. Or pick a project in Settings \u2192 Fusion cloud project.")
        path = f"{CURRENT_PROJECT_FOLDER}/{subfolder}"
    folder = project.rootFolder
    for name in [p.strip() for p in path.replace("\\", "/").split("/") if p.strip()]:
        match = None
        for i in range(folder.dataFolders.count):
            if folder.dataFolders.item(i).name.strip().lower() == name.lower():
                match = folder.dataFolders.item(i)
                break
        folder = match or folder.dataFolders.add(name)
    return project, folder


def save_to_cloud(app: Any, part: dict[str, Any], project_name: str) -> dict[str, Any]:
    """Save a library part as a Fusion design in <project>/<category>, so it can be inserted by reference."""
    path = part.get("model_path") or ""
    if os.path.splitext(path)[1].lower() not in _IMPORTABLE:
        raise ValueError("Only STEP/IGES/SAT/SMT/F3D parts can be saved to the Fusion cloud.")
    project, folder = _folder(app, project_name, str(part.get("category") or "uncategorized"))
    name = str(part.get("name") or part.get("id"))
    for i in range(folder.dataFiles.count):
        existing = folder.dataFiles.item(i)
        if existing.name.strip().lower() == name.strip().lower():
            return {"ok": True, "skipped": True, "data_file_id": existing.id, "project": project.name,
                    "folder": folder.name, "message": f"{name} is already in {project.name}/{folder.name}."}
    previous = app.activeDocument
    doc = app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)
    try:
        design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
        if not _import_to_target(app, path, design.rootComponent):
            raise RuntimeError("Fusion could not import the model.")
        _stamp(design.rootComponent, part)
        doc.saveAs(name, folder, f"{part.get('id')}: {part.get('mpn') or ''} {part.get('manufacturer') or ''}".strip(), "")
        data_file = None
        for _ in range(50):  # the cloud id appears once the first upload is registered
            adsk.doEvents()
            try:
                data_file = doc.dataFile
            except Exception:
                data_file = None
            if data_file is not None:
                break
            time.sleep(0.2)
        return {"ok": True, "data_file_id": data_file.id if data_file else None, "project": project.name,
                "folder": folder.name, "message": f"Saved {name} to {project.name}/{folder.name}."}
    finally:
        try:
            doc.close(False)
        except Exception:
            pass
        if previous:
            try:
                previous.activate()
            except Exception:
                pass


# Appearance properties that hold the visible base colour, best first (Fusion appearance ids).
_BASE_COLOR_IDS = ("opaque_albedo", "generic_diffuse", "metal_f0", "layered_diffuse", "transparent_color",
                   "wood_early_color", "concrete_albedo", "stone_color", "ceramic_color", "glazing_transmittance_color")
_NOT_BASE = ("tint", "emission", "luminance", "glow", "reflect", "specular", "sheen", "highlight")


def _appearance_color(appearance: Any) -> tuple[int, int, int] | None:
    """The base colour of an appearance (STEP colours arrive as appearances). Appearances carry several
    colour properties (tint, emission, ...): pick the base one."""
    try:
        props = appearance.appearanceProperties
        colors = []
        for i in range(props.count):
            prop = adsk.core.ColorProperty.cast(props.item(i))
            color = prop.value if prop else None
            if color is not None:
                colors.append((str(prop.id or "").lower(), str(prop.name or "").lower(), color))
        ranked = [c for key in _BASE_COLOR_IDS for c in colors if c[0] == key]
        ranked += [c for c in colors if c[1] == "color"]
        ranked += [c for c in colors if not any(word in c[0] + " " + c[1] for word in _NOT_BASE)]
        if ranked:
            color = ranked[0][2]
            return (int(color.red), int(color.green), int(color.blue))
    except Exception:
        pass
    return None


def _transformed(coords: list[float], m: Any) -> list[float]:
    cell = [[m.getCell(r, c) for c in range(4)] for r in range(3)]
    out: list[float] = []
    for i in range(0, len(coords) - 2, 3):
        x, y, z = coords[i], coords[i + 1], coords[i + 2]
        out.extend(row[0] * x + row[1] * y + row[2] * z + row[3] for row in cell)
    return out


def _calc(entity: Any) -> tuple[list[float], list[int]]:
    """Triangles of a body or face: Fusion's cached display mesh when there is one (fast), else a
    coarse new tessellation."""
    mesh = None
    try:
        mesh = entity.meshManager.displayMeshes.bestMesh
    except Exception:
        mesh = None
    if mesh is None or not mesh.nodeCount:
        calc = entity.meshManager.createMeshCalculator()
        calc.setQuality(adsk.fusion.TriangleMeshQualityOptions.LowQualityTriangleMesh)
        mesh = calc.calculate()
    return list(mesh.nodeCoordinatesAsDouble), list(mesh.nodeIndices)


def _meshes(body: Any, transform: Any = None) -> list[Any]:
    """Triangles of a body, one mesh per face so per-face colours show (STEP files often colour faces,
    e.g. a black IC body with tin pins), in world coordinates."""
    base = _appearance_color(body.appearance) or preview.DEFAULT_COLOR
    out = []
    try:
        for i in range(body.faces.count):
            if i % 100 == 99:
                adsk.doEvents()  # keep Fusion responsive on parts with many faces
            face = body.faces.item(i)
            coords, indices = _calc(face)
            out.append((coords, indices, _appearance_color(face.appearance) or base))
    except Exception:
        out = []
    if not out:
        coords, indices = _calc(body)
        out = [(coords, indices, base)]
    return [(_transformed(c, transform) if transform else c, idx, color) for c, idx, color in out]


def model_meshes(app: Any, path: str) -> list[Any]:
    """Tessellate a model in a temporary design (hidden where Fusion allows it), closed again without
    saving; the user's designs are not touched. (TemporaryBRepManager.createFromFile rejects STEP files
    in current Fusion, and would drop their colours anyway.)"""
    previous = app.activeDocument
    try:
        doc = app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType, False)  # hidden, where supported
    except Exception:
        doc = app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)
    try:
        design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
        _allow_components(design)
        if not _import_to_target(app, path, design.rootComponent):
            raise RuntimeError("Fusion could not import the model.")
        root = design.rootComponent
        meshes = [m for i in range(root.bRepBodies.count) for m in _meshes(root.bRepBodies.item(i))]
        for i in range(root.allOccurrences.count):  # proxies in the root context: transform2 is world
            occ = root.allOccurrences.item(i)
            if occ.isLightBulbOn:
                meshes += [m for j in range(occ.component.bRepBodies.count)
                           for m in _meshes(occ.component.bRepBodies.item(j), occ.transform2)]
        return meshes
    finally:
        try:
            doc.close(False)
        finally:
            if previous:
                try:
                    previous.activate()
                except Exception:
                    pass


def mesh_size_mm(meshes: list[Any], scale: float = 10.0) -> list[float] | None:
    """Bounding-box size of meshes in mm (Fusion meshes are in cm)."""
    xs, ys, zs = [], [], []
    for coords, _indices, _color in meshes:
        xs += coords[0::3]
        ys += coords[1::3]
        zs += coords[2::3]
    if not xs:
        return None
    return [round((max(v) - min(v)) * scale, 3) for v in (xs, ys, zs)]


def make_preview(app: Any, part: dict[str, Any]) -> dict[str, Any]:
    """Render preview.png in the part folder from the part's model. Parts whose size could not be read
    from the file (Fusion .f3d archives) get it from the tessellated model too."""
    path = part.get("model_path") or ""
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(f"Model file missing for {part.get('name')}: {path}")
    from_fusion = not path.lower().endswith(".stl")
    if not from_fusion:
        meshes = preview.stl_mesh(path)
    elif os.path.splitext(path)[1].lower() in _IMPORTABLE:
        meshes = model_meshes(app, path)
    else:
        raise ValueError(f"No preview for {os.path.splitext(path)[1]} files.")
    target = os.path.join(part["folder"], preview.PREVIEW_NAME)
    with open(target, "wb") as f:
        f.write(preview.render(meshes))
    if from_fusion and not part.get("size_mm"):
        record_path = os.path.join(part["folder"], "part.json")
        try:
            with open(record_path, encoding="utf-8") as f:
                record = json.load(f)
            record["size_mm"] = mesh_size_mm(meshes)
            with open(record_path, "w", encoding="utf-8") as f:
                json.dump(record, f, indent=2, ensure_ascii=False)
        except (OSError, ValueError):
            pass
    return {"ok": True, "preview": target, "message": f"Made a preview of {part.get('name')}."}
