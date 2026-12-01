"""Operations that run inside Fusion, on its main thread (called by the FusionPartsLibrary add-in)."""
from __future__ import annotations

import os
import time
from typing import Any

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


def _folder(app: Any, project_name: str, subfolder: str) -> tuple[Any, Any]:
    hub = app.data.activeHub
    project = None
    for i in range(hub.dataProjects.count):
        candidate = hub.dataProjects.item(i)
        if candidate.name.strip().lower() == project_name.strip().lower():
            project = candidate
            break
    if project is None:
        project = hub.dataProjects.add(project_name)
    folder = project.rootFolder
    for name in [p.strip() for p in subfolder.replace("\\", "/").split("/") if p.strip()]:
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
