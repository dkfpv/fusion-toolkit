"""Operations that run inside Fusion, on its main thread (called by the FusionPartsLibrary add-in)."""
from __future__ import annotations

import os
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


def _active_design(app: Any) -> Any:
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        raise ValueError("Open or create a Fusion design first.")
    return design


def _stamp(component: Any, part: dict[str, Any]) -> None:
    number = str(part.get("mpn") or part.get("id") or "")
    for setter, value in (("partNumber", number), ("description", part.get("name") or "")):
        if value:
            try:
                setattr(component, setter, value)
            except Exception:
                pass
    for key in ("id", "mpn", "manufacturer", "supplier", "category"):
        if part.get(key):
            try:
                component.attributes.add(ATTR_GROUP, key, str(part[key]))
            except Exception:
                pass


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
            app.importManager.importToTarget(_options(app, path), root)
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
    doc = app.importManager.importToNewDocument(_options(app, path))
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
        if not app.importManager.importToTarget(_options(app, path), design.rootComponent):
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


def _body_color(body: Any) -> tuple[int, int, int]:
    """The first colour of a body's appearance (STEP colours arrive as appearances), else neutral grey."""
    try:
        props = body.appearance.appearanceProperties
        for i in range(props.count):
            prop = adsk.core.ColorProperty.cast(props.item(i))
            color = prop.value if prop else None
            if color is not None:
                return (int(color.red), int(color.green), int(color.blue))
    except Exception:
        pass
    return preview.DEFAULT_COLOR


def _transformed(coords: list[float], m: Any) -> list[float]:
    cell = [[m.getCell(r, c) for c in range(4)] for r in range(3)]
    out: list[float] = []
    for i in range(0, len(coords) - 2, 3):
        x, y, z = coords[i], coords[i + 1], coords[i + 2]
        out.extend(row[0] * x + row[1] * y + row[2] * z + row[3] for row in cell)
    return out


def model_meshes(app: Any, path: str) -> list[Any]:
    """Tessellate a model in a hidden, temporary design (closed again without saving)."""
    previous = app.activeDocument
    try:
        doc = app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType, False)  # not shown
    except TypeError:
        doc = app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)
    try:
        design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
        _allow_components(design)
        if not app.importManager.importToTarget(_options(app, path), design.rootComponent):
            raise RuntimeError("Fusion could not import the model.")
        meshes: list[Any] = []

        def add(body: Any, transform: Any) -> None:
            calc = body.meshManager.createMeshCalculator()
            calc.setQuality(adsk.fusion.TriangleMeshQualityOptions.LowQualityTriangleMesh)
            mesh = calc.calculate()
            coords = list(mesh.nodeCoordinatesAsDouble)
            meshes.append((_transformed(coords, transform) if transform else coords,
                           list(mesh.nodeIndices), _body_color(body)))

        root = design.rootComponent
        for i in range(root.bRepBodies.count):
            add(root.bRepBodies.item(i), None)
        for i in range(root.allOccurrences.count):  # proxies in the root context: transform2 is world
            occ = root.allOccurrences.item(i)
            if not occ.isLightBulbOn:
                continue
            for j in range(occ.component.bRepBodies.count):
                add(occ.component.bRepBodies.item(j), occ.transform2)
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


def make_preview(app: Any, part: dict[str, Any]) -> dict[str, Any]:
    """Render preview.png in the part folder from the part's own model."""
    path = part.get("model_path") or ""
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(f"Model file missing for {part.get('name')}: {path}")
    if path.lower().endswith(".stl"):
        meshes = preview.stl_mesh(path)
    elif os.path.splitext(path)[1].lower() in _IMPORTABLE:
        meshes = model_meshes(app, path)
    else:
        raise ValueError(f"No preview for {os.path.splitext(path)[1]} files.")
    target = os.path.join(part["folder"], preview.PREVIEW_NAME)
    with open(target, "wb") as f:
        f.write(preview.render(meshes))
    return {"ok": True, "preview": target, "message": f"Made a preview of {part.get('name')}."}
