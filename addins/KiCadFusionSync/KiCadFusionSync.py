# KiCad–Fusion saved-file co-design bridge. All Fusion API operations run on the UI thread.
import json
import math
import os
import queue
import re
import sys
import threading
import traceback
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
import adsk.core
import adsk.fusion

HOST, PORT = "127.0.0.1", 18766
CUSTOM_EVENT_ID = "KiCadFusionSyncBridgeCommandEvent"
PALETTE_ID = "KiCadFusionSyncPanel"
COMMANDS = {
    "KiCadFusionSyncImportBtn": ("KiCad: Import & Link PCB…", "import"),
    "KiCadFusionSyncPanelBtn": ("KiCad: Sync Panel", "check"),
    "KiCadFusionSyncUpdateBtn": ("KiCad: Update from KiCad", "update"),
    "KiCadFusionSyncPushBtn": ("KiCad: Send Changes to KiCad", "push"),
    "KiCadFusionSyncRollbackBtn": ("KiCad: Rollback PCB", "rollback"),
}
_app = _ui = _custom_event = _event_handler = _server = _server_thread = None
_cmd_queue = queue.Queue()
_ui_handlers = []
_stop_event = threading.Event()
_watch_thread = None
_poll_pending = threading.Event()
_palette_data = {"ok": True, "status": "unlinked", "message": "Import a PCB or explicitly link an existing assembly."}
_last_notification = {}
_last_watch_signature = None
_watch_path = None  # board the watcher thread pre-reads, so the UI thread finds it already parsed
_busy = False
# Fusion has no "theme changed" event: re-check after every command (closing Preferences is one) and, while the
# panel is open, on the 2-second watch loop (Fusion can follow the Mac's light/dark setting by itself).
_theme_sent = None    # the theme the panel was last given
_panel_open = False
_command_terminated = None


# Fusion attribute group used to tag linked occurrences, sketches and containers.
# Documents linked by earlier releases used "Legacy"; those are still read and cleaned up.
ATTR_GROUP = "KiCadSync"
LEGACY_ATTR_GROUPS = ("Legacy",)


def _attr(entity, key):
    for group in (ATTR_GROUP,) + LEGACY_ATTR_GROUPS:
        found = entity.attributes.itemByName(group, key)
        if found:
            return found
    return None


def _del_attr(entity, key):
    for group in (ATTR_GROUP,) + LEGACY_ATTR_GROUPS:
        found = entity.attributes.itemByName(group, key)
        if found:
            found.deleteMe()


_core_mtime = 0.0


def _core():
    global _core_mtime
    root = str(Path(__file__).resolve().parents[2])
    if root not in sys.path: sys.path.insert(0, root)
    import importlib
    import kicad_fusion_sync.core as core
    try:
        cur_mtime = os.path.getmtime(core.__file__)
        if _core_mtime and cur_mtime > _core_mtime:
            importlib.reload(core.model)
            importlib.reload(core)
        _core_mtime = cur_mtime
    except Exception:
        pass
    return core


def _core_call(name, *args, **kwargs):
    core = _core()
    previous = core.call_fusion_bridge
    def in_process(action, payload=None, **ignored):
        result = _execute_on_main_thread({"command": action, "payload": payload or {}})
        result.setdefault("connected", True)
        return result
    core.call_fusion_bridge = in_process
    try: return getattr(core, name)(*args, **kwargs)
    finally: core.call_fusion_bridge = previous


def _multiply(a, b):
    result = adsk.core.Matrix3D.create()
    for i in range(4):
        for j in range(4):
            result.setCell(i,j,sum(a.getCell(i,k)*b.getCell(k,j) for k in range(4)))
    return result


def _capture_pending_positions(design):
    # Adding an import feature recomputes the timeline. Capture uncommitted moves first,
    # otherwise Fusion can silently snap occurrences back to their previous positions.
    if hasattr(design, 'snapshots') and design.snapshots.hasPendingSnapshot:
        design.snapshots.add()


def _guard_document(payload):
    expected = payload.get("pcb_file")
    actual = _get_active_pcb_info().get("pcb_file")
    if expected and actual and Path(actual).resolve() != Path(expected).resolve():
        raise ValueError("Active Fusion document is linked to another PCB")


def _execute_on_main_thread(req):
    cmd = req.get("action") or req.get("command") or "ping"
    payload = req.get("payload") or {}
    if cmd in ("ping", "status"):
        return dict(ok=True, connected=True, bridge="KiCadFusionSync", protocol_version=2,
                    active_document=_app.activeDocument.name if _app.activeDocument else None,
                    version="2.0.0", fusion_version=_app.version)
    if cmd == "theme": return _sync_theme()
    if cmd == "poll":
        _poll_pending.clear()
        _poll_changes()
        return dict(ok=True)
    if cmd == "export_finished": return _finish_export(payload)
    if cmd == "export_failed":
        global _busy
        _busy = False
        _publish(dict(ok=False, error=payload["error"]), True)
        return dict(ok=False)
    if cmd == "get_active_pcb_info": return _get_active_pcb_info()
    if cmd in ("extract_pcb_state", "tag_pcb_occurrences", "apply_placements", "replace_board_geometry", "update_board_outline"):
        _guard_document(payload)
    if cmd == "extract_pcb_state": return _extract_pcb_state(payload)
    if cmd == "tag_pcb_occurrences": return _tag_pcb_occurrences(payload)
    if cmd == "import_board": return _import_board(payload)
    if cmd == "replace_board_geometry": return _import_board(payload, replace=True)
    if cmd == "update_board_outline": return _update_board_outline(payload)
    if cmd == "apply_placements": return _apply_placements(payload)
    if cmd in ("create_interface_sketch", "create_pcb_sketch"):
        iface = payload.get("interface")
        if iface is None: iface = json.loads(Path(payload["interface_file"]).read_text())
        return _create_interface_sketch(iface)
    if cmd == "import_step":
        # Compatibility endpoint for callers using the old transport.
        path = payload.get("path") or payload.get("step_path")
        return _import_board(dict(step_file=path, board_name=Path(path).stem, pcb_file=payload.get("pcb_file", ""), interface={}))
    return dict(ok=False, error="Unknown command: "+cmd)


def _find_pcb_container_occurrence(root, board_hint=""):
    matches = []
    for occ in root.occurrences:
        if _attr(occ, "sync_history"):
            continue
        attr = _attr(occ, "kicad_board_name")
        if attr and (not board_hint or attr.value == board_hint):
            matches.append(occ)
    if len(matches) > 1:
        raise ValueError("Multiple linked PCB instances found; use a separate Fusion document per linked board")
    if matches:
        return matches[0]
    # Legacy imported STEP assemblies can be explicitly linked once.
    matches = [o for o in root.occurrences if board_hint and o.component.name.lower() == board_hint.lower()
               and not _attr(o, "sync_history")]
    if len(matches) > 1: raise ValueError("Ambiguous PCB assembly; select a unique board name")
    return matches[0] if matches else None


def _leaves(occurrences):
    result = []
    for occ in occurrences:
        native = occ.nativeObject or occ
        if _attr(occ, "sync_history") or _attr(native, "sync_history"):
            continue
        if occ.component.bRepBodies.count:
            result.append(occ)
        else:
            result.extend(_leaves(occ.childOccurrences))
    return result


_LAYER_SUFFIX_KINDS = (
    ('_silkscreen', 'silkscreen'),
    ('_soldermask', 'soldermask'),
    ('_pads', 'pads'),
    ('_pad', 'pads'),
    ('_copper', 'copper'),
    ('_via', 'copper'),
    ('_tracks', 'copper'),
    ('_zones', 'copper'),
)


def _is_substrate(occ, board_name=""):
    name = re.sub(r'\s+\(\d+\)$', '', occ.component.name.lower())
    role = _attr(occ, 'kicad_role')
    native = occ.nativeObject or occ
    role = role or _attr(native, 'kicad_role')
    if role and role.value == 'pcb_substrate':
        return True
    b = re.sub(r'_pcba$', '', (board_name or '').strip().lower())
    if b:
        return name in ('pcb', 'board', 'pcb_body', f'{b}_pcb')
    return name in ('pcb', 'board', 'pcb_body') or name.endswith('_pcb')


def _board_layer_kind(occ, board_name=""):
    name = re.sub(r'\s+\(\d+\)$', '', occ.component.name.lower())
    b = re.sub(r'_pcba$', '', (board_name or '').strip().lower())
    for suffix, kind in _LAYER_SUFFIX_KINDS:
        if name == suffix.lstrip('_') or (f'{b}{suffix}' == name if b else name.endswith(suffix)):
            return kind
    role = _attr(occ, 'kicad_role')
    native = occ.nativeObject or occ
    role = role or _attr(native, 'kicad_role')
    if role and role.value == 'pcb_layer':
        for suffix, kind in _LAYER_SUFFIX_KINDS:
            if name.endswith(suffix):
                return kind
        return 'layer'
    return None


def _is_board_layer(occ, board_name=""):
    return bool(_board_layer_kind(occ, board_name))


def _get_active_pcb_info() -> dict:
    """Return the linked KiCad board name and `.kicad_pcb` path for the active Fusion document."""
    design = adsk.fusion.Design.cast(_app.activeProduct)
    if not design:
        return {"ok": False, "error": "No active Fusion 360 Design"}
    root = design.rootComponent
    attr_board = _attr(root, "kicad_board_name")
    attr_path = _attr(root, "kicad_pcb_path")
    board_name = attr_board.value if attr_board else None
    pcb_path = attr_path.value if attr_path else None

    if not board_name or not pcb_path:
        for occ in root.occurrences:
            ab = _attr(occ, "kicad_board_name")
            ap = _attr(occ, "kicad_pcb_path")
            if ab and not board_name:
                board_name = ab.value
            if ap and not pcb_path:
                pcb_path = ap.value
            if board_name and pcb_path:
                break

    if not board_name:
        doc_name = _app.activeDocument.name if _app.activeDocument else ""
        board_name = doc_name.split(" ")[0]

    if pcb_path:
        try:
            resolved = str(Path(pcb_path).expanduser().resolve())
            if Path(resolved).is_file():
                pcb_path = resolved
        except Exception:
            pass

    return {
        "ok": True,
        "board_name": board_name,
        "pcb_file": pcb_path,
        "document_name": _app.activeDocument.name if _app.activeDocument else None,
    }


def _matrix_to_kicad_pose(mat: adsk.core.Matrix3D) -> dict:
    """Convert a Fusion 360 occurrence Matrix3D (cm, Y-up) to KiCad coordinates (mm, Y-down)."""
    tx_mm = round(mat.getCell(0, 3) * 10.0, 6)
    ty_mm = round(mat.getCell(1, 3) * 10.0, 6)
    tz_mm = round(mat.getCell(2, 3) * 10.0, 6)
    kx_mm = tx_mm
    ky_mm = round(-ty_mm, 6)

    r00 = mat.getCell(0, 0)
    r10 = mat.getCell(1, 0)
    r22 = mat.getCell(2, 2)
    yaw_rad = math.atan2(r10, r00)
    yaw_deg = round((math.degrees(yaw_rad)) % 360.0, 4)

    return {
        "kx_mm": kx_mm,
        "ky_mm": ky_mm,
        "z_mm": tz_mm,
        "yaw_deg": yaw_deg,
        "is_flipped_z": r22 < -0.5,
        "r00": round(r00, 6),
        "r01": round(mat.getCell(0, 1), 6),
        "r10": round(r10, 6),
        "r11": round(mat.getCell(1, 1), 6),
        "r22": round(r22, 6),
        **{f"r{i}{j}": round(mat.getCell(i, j), 6) for i,j in ((0,2),(1,2),(2,0),(2,1))},
    }


def _is_drilled_slot(coedges, pt):
    """True for an inner loop shaped like a drilled oval hole: two equal straight sides joined by
    arcs of one radius around two centres (a stadium), as KiCad cuts for slotted pads."""
    T=adsk.core.Curve3DTypes
    kinds=[c.edge.geometry.curveType for c in coedges]
    if any(k not in (T.Line3DCurveType,T.Arc3DCurveType) for k in kinds) or kinds.count(T.Line3DCurveType)!=2: return False
    arcs=[adsk.core.Arc3D.cast(c.edge.geometry) for c in coedges if c.edge.geometry.curveType==T.Arc3DCurveType]
    if not arcs or any(abs(a.radius-arcs[0].radius)>.001 for a in arcs): return False
    centers=[]
    for a in arcs:
        c=pt(a.center)
        if not any(math.dist(c,o)<.01 for o in centers): centers.append(c)
    if len(centers)!=2: return False
    axis=math.dist(*centers)
    lines=[c.edge for c in coedges if c.edge.geometry.curveType==T.Line3DCurveType]
    return all(abs(math.dist(pt(e.startVertex.geometry),pt(e.endVertex.geometry))-axis)<.01 for e in lines)


def _extract_face_loops_and_holes(body, body_transform=None, kicad_edges=None):
    """Outline of the PCB body's top face. Round holes and oval slots count as outline only when KiCad
    has them on Edge.Cuts: pin, via and NPTH holes are drills, and the body keeps them where they were
    cut even after a received move, so matching them to footprint positions is not reliable. Other
    inner loops (a cutout drawn in Fusion) are always outline."""
    kicad_edges=kicad_edges or []
    edge_points=[e[k] for e in kicad_edges for k in ('start_mm','mid_mm','end_mm') if e.get(k)]
    edge_points+=[q for e in kicad_edges for q in e.get('points_mm') or []]
    faces=[]
    for face in body.faces:
        if face.geometry.surfaceType != adsk.core.SurfaceTypes.PlaneSurfaceType: continue
        normal=adsk.core.Plane.cast(face.geometry).normal.copy()
        if body_transform: normal.transformBy(body_transform)
        if abs(normal.z)>.999: faces.append(face)
    if not faces: return dict(primitives=[],holes=[],bbox_mm=None)
    # Largest horizontal face avoids tiny coplanar pad faces. Coordinates remain in the board frame.
    face=max(faces,key=lambda f:f.area)
    def pt(point):
        point=point.copy()
        if body_transform: point.transformBy(body_transform)
        return [round(point.x*10,6),round(-point.y*10,6)]
    primitives,holes=[],[]
    for loop in face.loops:
        coedges=list(loop.coEdges)
        circular=None
        if not loop.isOuter and len(coedges)==1 and coedges[0].edge.geometry.curveType==adsk.core.Curve3DTypes.Circle3DCurveType:
            c=adsk.core.Circle3D.cast(coedges[0].edge.geometry); circular=(pt(c.center),c.radius*20)
        elif not loop.isOuter and len(coedges)==2 and all(c.edge.geometry.curveType==adsk.core.Curve3DTypes.Arc3DCurveType for c in coedges):
            c0,c1=[adsk.core.Arc3D.cast(c.edge.geometry) for c in coedges]
            if math.dist(pt(c0.center),pt(c1.center))<.01 and abs(c0.radius-c1.radius)<.001:
                circular=(pt(c0.center),c0.radius*20)
        if circular:
            center,diameter=circular
            holes.append(dict(x_mm=center[0],y_mm=center[1],drill_mm=diameter))
            if not any(math.hypot(center[0]-e['center_mm'][0],center[1]-e['center_mm'][1])<.02 and abs(diameter-2*e['radius_mm'])<.02
                       for e in kicad_edges if e.get('type')=='gr_circle'):
                continue
        elif not loop.isOuter and _is_drilled_slot(coedges,pt):
            corners=[pt(v.geometry) for c in coedges for v in (c.edge.startVertex,c.edge.endVertex)]
            if not all(any(math.dist(q,e)<.02 for e in edge_points) for q in corners):
                continue
        for ce in coedges:
            edge=ce.edge; geom=edge.geometry; kind=geom.curveType
            if kind==adsk.core.Curve3DTypes.Circle3DCurveType:
                c=adsk.core.Circle3D.cast(geom)
                primitives.append(dict(type='gr_circle',center_mm=pt(c.center),radius_mm=c.radius*10))
                continue
            start,end=pt(edge.startVertex.geometry),pt(edge.endVertex.geometry)
            if kind==adsk.core.Curve3DTypes.Line3DCurveType:
                primitives.append(dict(type='gr_line',start_mm=start,end_mm=end,points_mm=[start,end]))
            elif kind==adsk.core.Curve3DTypes.Arc3DCurveType:
                ev=edge.evaluator; ok,a,b=ev.getParameterExtents(); ok,mid=ev.getPointAtParameter((a+b)/2)
                middle=pt(mid)
                primitives.append(dict(type='gr_arc',start_mm=start,mid_mm=middle,end_mm=end,points_mm=[start,middle,end]))
            else:
                raise ValueError('PCB body has unsupported spline/elliptical edges; use an exact line/arc outline sketch')
    points=[]
    for p in primitives:
        if p['type']=='gr_circle':
            x,y=p['center_mm'];r=p['radius_mm'];points.extend([[x-r,y-r],[x+r,y+r]])
        else: points.extend(p['points_mm'])
    bbox=None
    if points:
        xs,ys=zip(*points)
        bbox=dict(min_xy_mm=[min(xs),min(ys)],max_xy_mm=[max(xs),max(ys)],width_mm=max(xs)-min(xs),height_mm=max(ys)-min(ys))
    return dict(primitives=primitives,holes=holes,bbox_mm=bbox)


def _extract_sketch_outline(sketch: adsk.fusion.Sketch) -> dict:
    """Extract Edge.Cuts outline primitives and mounting holes from a 2D Fusion Sketch."""
    primitives = []
    holes = []
    xs = []
    ys = []
    if any(not c.isConstruction and c.objectType not in (adsk.fusion.SketchLine.classType(),adsk.fusion.SketchArc.classType(),adsk.fusion.SketchCircle.classType()) for c in sketch.sketchCurves):
        raise ValueError("Outline sketch supports lines, circular arcs, and circles only")

    def sk_pt_to_kicad(pt3d: adsk.core.Point3D) -> list[float]:
        wpt = sketch.sketchToModelSpace(pt3d)
        return [round(wpt.x * 10.0, 4), round(-wpt.y * 10.0, 4)]

    for line in sketch.sketchCurves.sketchLines:
        if line.isConstruction:
            continue
        p0 = sk_pt_to_kicad(line.startSketchPoint.geometry)
        p1 = sk_pt_to_kicad(line.endSketchPoint.geometry)
        if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) < 0.01:
            continue
        xs.extend([p0[0], p1[0]])
        ys.extend([p0[1], p1[1]])
        primitives.append({
            "type": "gr_line",
            "start_mm": p0,
            "end_mm": p1,
            "points_mm": [p0, p1],
        })

    for arc in sketch.sketchCurves.sketchArcs:
        if arc.isConstruction:
            continue
        p0 = sk_pt_to_kicad(arc.startSketchPoint.geometry)
        p1 = sk_pt_to_kicad(arc.endSketchPoint.geometry)
        ev = arc.geometry.evaluator
        _, s_param, e_param = ev.getParameterExtents()
        _, mid_pt = ev.getPointAtParameter(0.5 * (s_param + e_param))
        pm = sk_pt_to_kicad(mid_pt)
        xs.extend([p0[0], pm[0], p1[0]])
        ys.extend([p0[1], pm[1], p1[1]])
        primitives.append({
            "type": "gr_arc",
            "start_mm": p0,
            "mid_mm": pm,
            "end_mm": p1,
            "points_mm": [p0, pm, p1],
        })

    for circ in sketch.sketchCurves.sketchCircles:
        if circ.isConstruction:
            continue
        c = sk_pt_to_kicad(circ.centerSketchPoint.geometry)
        diam_mm = round(circ.radius * 20.0, 4)
        r_mm = round(circ.radius * 10.0, 4)
        xs.extend([c[0] - r_mm, c[0] + r_mm])
        ys.extend([c[1] - r_mm, c[1] + r_mm])
        primitives.append({"type": "gr_circle", "center_mm": c, "radius_mm": r_mm, "points_mm": [c]})

    bbox_mm = None
    if xs and ys:
        min_x, max_x = round(min(xs), 4), round(max(xs), 4)
        min_y, max_y = round(min(ys), 4), round(max(ys), 4)
        bbox_mm = {
            "min_xy_mm": [min_x, min_y],
            "max_xy_mm": [max_x, max_y],
            "width_mm": round(max_x - min_x, 4),
            "height_mm": round(max_y - min_y, 4),
        }

    return {"primitives": primitives, "holes": holes, "bbox_mm": bbox_mm}


def _extract_pcb_state(payload: dict) -> dict:
    """Extract all 3D component occurrences, PCB board outline, and mounting holes from the active Fusion design."""
    design = adsk.fusion.Design.cast(_app.activeProduct)
    if not design:
        return {"ok": False, "error": "No active Fusion 360 Design"}
    root = design.rootComponent
    board_name = payload.get("board_name") or _get_active_pcb_info().get("board_name") or ""

    container_occ = _find_pcb_container_occurrence(root, board_name)
    if container_occ:
        attr_b = _attr(container_occ, "kicad_board_name")
        if attr_b and attr_b.value:
            board_name = attr_b.value
        occ_list = _leaves(container_occ.childOccurrences)
        container_inv = container_occ.transform2.copy()
        container_inv.invert()
        container_name = container_occ.name
    else:
        occ_list = _leaves(root.occurrences)
        container_inv = None
        container_name = root.name

    occurrences_out = []
    pcb_body = None
    pcb_body_mat = None

    for occ in occ_list:
        world_mat = occ.transform2.copy()
        rel_mat = world_mat.copy()
        if container_inv:
            rel_mat = _multiply(container_inv, world_mat)

        pose = _matrix_to_kicad_pose(rel_mat)
        comp = occ.component
        occ_name = occ.name
        comp_name = comp.name

        attr_ref = _attr(occ, "kicad_ref")
        attr_uuid = _attr(occ, "kicad_uuid")
        attr_role = _attr(occ, "kicad_role")

        is_pcb_substrate = _is_substrate(occ, board_name)
        layer_kind = _board_layer_kind(occ, board_name)
        is_board_layer = bool(layer_kind)
        if is_pcb_substrate and comp.bRepBodies.count > 0 and pcb_body is None:
            pcb_body = comp.bRepBodies.item(0)
            pcb_body_mat = rel_mat

        occurrences_out.append({
            "name": occ_name,
            "component_name": comp_name,
            "full_path_name": occ.fullPathName,
            "is_pcb_substrate": is_pcb_substrate,
            "is_board_layer": is_board_layer,
            "board_layer_kind": layer_kind,
            "kicad_ref": attr_ref.value if attr_ref else None,
            "kicad_uuid": attr_uuid.value if attr_uuid else None,
            "kicad_role": attr_role.value if attr_role else None,
            "kx_mm": pose["kx_mm"],
            "ky_mm": pose["ky_mm"],
            "z_mm": pose["z_mm"],
            "yaw_deg": pose["yaw_deg"],
            "is_flipped_z": pose["is_flipped_z"],
            "r00": pose["r00"],
            "r01": pose["r01"],
            "r10": pose["r10"],
            "r11": pose["r11"],
            "r22": pose["r22"],
            **{k: pose[k] for k in ("r02", "r12", "r20", "r21")},
        })

    if pcb_body is None and root.bRepBodies.count > 0:
        pcb_body = root.bRepBodies.item(0)
        pcb_body_mat = None

    pcb_outline = {"primitives": [], "holes": [], "bbox_mm": None}
    if pcb_body is not None:
        path = _get_active_pcb_info().get("pcb_file") or payload.get("pcb_file")
        kicad_edges = []
        if path:
            try: saved = _core()._read_link(Path(path))["kicad"]
            except ValueError: saved = _core()._board_state(Path(path))
            kicad_edges = saved.get("edges", [])
        pcb_outline = _extract_face_loops_and_holes(pcb_body, pcb_body_mat, kicad_edges)

    sketch_outline = None
    sketch_modified = False
    target_sketch = None
    sketches = container_occ.component.sketches if container_occ else root.sketches
    explicit = [sk for sk in sketches if sk.name.lower() in ("ecad_outline", "board_outline", "edge_cuts", "edge.cuts")]
    chosen = [sk for sk in sketches if _attr(sk, "sync_selected_outline")]
    linked = [sk for sk in sketches if _attr(sk, "sync_outline") and not _attr(sk, "sync_history")]
    if len(explicit) > 1: raise ValueError("Choose one outline sketch named ECAD_Outline")
    if chosen:
        if len(chosen) != 1: raise ValueError("Select only one PCB outline sketch")
        target_sketch = chosen[0]
        sketch_modified = True
    elif explicit:
        target_sketch = explicit[0]
        sketch_modified = True
    elif len(linked) == 1:
        target_sketch = linked[0]
    elif not pcb_body and sketches.count == 1:
        target_sketch = sketches.item(0)
        sketch_modified = True
    if target_sketch:
        sketch_outline = _extract_sketch_outline(target_sketch)
        stamp = _attr(target_sketch, "sync_geometry")
        if stamp:
            sketch_modified = _core()._edge_signature(sketch_outline["primitives"]) != _core()._edge_signature(json.loads(stamp.value))

    # Construction circles carry mounting footprint UUIDs, separate from true Edge.Cuts circles.
    if target_sketch:
        existing_ids = {o.get("kicad_uuid") for o in occurrences_out}
        for c in target_sketch.sketchCurves.sketchCircles:
            attr = _attr(c, "kicad_uuid")
            if not attr or attr.value in existing_ids: continue
            point = target_sketch.sketchToModelSpace(c.centerSketchPoint.geometry)
            ref = _attr(c, "kicad_ref")
            occurrences_out.append(dict(name="Mounting marker "+attr.value, component_name="mounting_marker",
                kicad_uuid=attr.value, kicad_ref=ref.value if ref else "", kicad_role="mounting_hole",
                is_pcb_substrate=False, kx_mm=point.x*10, ky_mm=-point.y*10, z_mm=point.z*10,
                yaw_deg=0, is_flipped_z=False, marker=True))
    holes_out = pcb_outline.get("holes", [])
    if sketch_modified and sketch_outline and sketch_outline.get("holes"):
        holes_out = sketch_outline["holes"]

    present_kinds = {o.get("board_layer_kind") for o in occurrences_out if o.get("board_layer_kind")}
    board_layers = {
        "include_silkscreen": "silkscreen" in present_kinds,
        "include_pads": "pads" in present_kinds,
        "include_soldermask": "soldermask" in present_kinds,
    }
    if container_occ:
        attr_opts = _attr(container_occ, "kicad_export_opts")
        if attr_opts and attr_opts.value:
            try:
                saved_opts = json.loads(attr_opts.value)
                for k in ("include_silkscreen", "include_pads", "include_soldermask"):
                    if k in saved_opts:
                        board_layers[k] = bool(saved_opts[k])
            except Exception:
                pass

    return {
        "ok": True,
        "connected": True,
        "document_name": _app.activeDocument.name if _app.activeDocument else None,
        "pcb_container": container_name,
        "kicad_pcb_path": _get_active_pcb_info().get("pcb_file"),
        "occurrences_count": len(occurrences_out),
        "occurrences": occurrences_out,
        "pcb_outline": pcb_outline,
        "sketch_outline": sketch_outline,
        "sketch_outline_modified": sketch_modified,
        "outline_source": f"sketch:{target_sketch.name}" if (sketch_modified or not pcb_outline.get("primitives")) and target_sketch else "3d_pcb_body",
        "pcb_holes": holes_out,
        "interface_outline": sketch_outline,
        "board_layers": board_layers,
    }


def _tag_pcb_occurrences(payload: dict) -> dict:
    """Stamp `kicad_ref` and `kicad_uuid` attributes onto Fusion occurrences."""
    design = adsk.fusion.Design.cast(_app.activeProduct)
    if not design:
        return {"ok": False, "error": "No active Fusion 360 Design"}
    root = design.rootComponent
    board_name = payload.get("board_name") or ""
    pcb_file = payload.get("pcb_file") or ""
    tags = payload.get("tags") or []

    if board_name:
        root.attributes.add(ATTR_GROUP, "kicad_board_name", str(board_name))
    if pcb_file:
        root.attributes.add(ATTR_GROUP, "kicad_pcb_path", str(pcb_file))

    container_occ = _find_pcb_container_occurrence(root, board_name)
    if container_occ:
        if board_name:
            container_occ.attributes.add(ATTR_GROUP, "kicad_board_name", str(board_name))
        if pcb_file:
            container_occ.attributes.add(ATTR_GROUP, "kicad_pcb_path", str(pcb_file))
        occ_list = _leaves(container_occ.childOccurrences)
    else:
        occ_list = _leaves(root.occurrences)

    occ_by_name = {occ.name: occ for occ in occ_list}
    occ_by_path = {occ.fullPathName: occ for occ in occ_list}
    tagged_count = 0
    for item in tags:
        oname = item.get("occurrence_name")
        occ = occ_by_path.get(item.get("full_path_name")) or occ_by_name.get(oname)
        if not occ:
            continue
        if item.get("ref"):
            occ.attributes.add(ATTR_GROUP, "kicad_ref", str(item["ref"]))
        if item.get("uuid"):
            occ.attributes.add(ATTR_GROUP, "kicad_uuid", str(item["uuid"]))
        if item.get("value"):
            occ.attributes.add(ATTR_GROUP, "kicad_value", str(item["value"]))
        if item.get("role"):
            occ.attributes.add(ATTR_GROUP, "kicad_role", str(item["role"]))
        tagged_count += 1

    return {"ok": True, "tagged_count": tagged_count}



def _create_interface_sketch(iface, container=None):
    design = adsk.fusion.Design.cast(_app.activeProduct)
    root = design.rootComponent
    container = container or _find_pcb_container_occurrence(root, iface.get('board_name', ''))
    component = container.component if container else root
    name = iface.get('board_name', 'PCB')+'_ECAD_Interface'
    existing = [s for s in component.sketches if s.name == name]
    if existing: raise ValueError('Interface sketch already exists; use Update from KiCad')
    sk = component.sketches.add(component.xYConstructionPlane)
    try:
        sk.name = name
        def pt(p): return adsk.core.Point3D.create(p[0]/10, -p[1]/10, 0)
        for p in _core().model.normalize_edges(iface.get('edge_primitives', [])):
            if p['type'] == 'gr_line':
                sk.sketchCurves.sketchLines.addByTwoPoints(pt(p['start_mm']), pt(p['end_mm']))
            elif p['type'] == 'gr_arc':
                sk.sketchCurves.sketchArcs.addByThreePoints(pt(p['start_mm']), pt(p['mid_mm']), pt(p['end_mm']))
            elif p['type'] == 'gr_circle':
                sk.sketchCurves.sketchCircles.addByCenterRadius(pt(p['center_mm']), p['radius_mm']/10)
        for h in iface.get('mounting_holes', []):
            c = sk.sketchCurves.sketchCircles.addByCenterRadius(pt([h['x_mm'],h['y_mm']]), (h.get('drill_mm') or 3.2)/20)
            c.isConstruction = True
            c.attributes.add(ATTR_GROUP, 'kicad_uuid',h['uuid'] or h['ref'])
            c.attributes.add(ATTR_GROUP, 'kicad_ref',h['ref'])
        sk.attributes.add(ATTR_GROUP, 'sync_outline','yes')
        sk.attributes.add(ATTR_GROUP, 'sync_geometry',json.dumps(_extract_sketch_outline(sk)['primitives']))
        sk.isVisible = False
        return dict(ok=True,sketch_name=name)
    except Exception:
        sk.deleteMe()
        raise


def _import_board(payload, replace=False):
    design = adsk.fusion.Design.cast(_app.activeProduct)
    if not design:
        _app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)
        design = adsk.fusion.Design.cast(_app.activeProduct)
    if hasattr(design, 'designIntent') and design.designIntent == adsk.fusion.DesignIntentTypes.PartDesignIntentType:
        design.designIntent = adsk.fusion.DesignIntentTypes.HybridDesignIntentType
    root = design.rootComponent
    actual = _get_active_pcb_info().get('pcb_file')
    if actual and Path(actual).resolve() != Path(payload['pcb_file']).resolve():
        raise ValueError('Use a separate Fusion document for another linked PCB')
    name = payload['board_name']
    old = _find_pcb_container_occurrence(root, name)
    if old and not replace:
        raise ValueError('Board already imported. Use Update from KiCad to avoid duplicate assemblies.')
    if replace and not old:
        raise ValueError('No linked PCB container found; import/link it first')
    if replace and _ui.activeCommand != 'SelectCommand':
        raise ValueError('Finish the current Fusion command before rebuilding geometry')
    transform = old.transform2.copy() if old else adsk.core.Matrix3D.create()
    if not old:
        pos = payload.get('position_mm', [0,0,0])
        transform.translation = adsk.core.Vector3D.create(*(v/10 for v in pos))
    _capture_pending_positions(design)
    new = root.occurrences.addNewComponent(transform)
    try:
        new.component.name = name+'_PCBA'
        path = payload.get('step_file')
        if path:
            options = _app.importManager.createSTEPImportOptions(path)
            if not _app.importManager.importToTarget(options, new.component):
                raise RuntimeError('Fusion STEP import failed')
        iface = payload.get('interface') or {}
        if payload.get('create_sketch', True): _create_interface_sketch(iface, new)
        new.attributes.add(ATTR_GROUP, 'kicad_board_name',name)
        new.attributes.add(ATTR_GROUP, 'kicad_pcb_path',payload.get('pcb_file',''))
        if payload.get('export_opts') is not None:
            new.attributes.add(ATTR_GROUP, 'kicad_export_opts',json.dumps(payload['export_opts']))
        if old:
            old.attributes.add(ATTR_GROUP, 'sync_history',time.strftime('%Y-%m-%dT%H:%M:%S'))
            old.isLightBulbOn = False
        root.attributes.add(ATTR_GROUP, 'kicad_board_name',name)
        root.attributes.add(ATTR_GROUP, 'kicad_pcb_path',payload.get('pcb_file',''))
        return dict(ok=True, imported_occurrence=new.name, previous_geometry_retained=bool(old))
    except Exception:
        new.deleteMe()
        raise


def _update_board_outline(payload):
    """Stage a board-only solid; retain footprints and the PCB container unchanged."""
    if _ui.activeCommand != 'SelectCommand':
        raise ValueError('Finish the current Fusion command before receiving the outline')
    pcb = Path(payload['pcb_file'])
    if _core().sha256_file(pcb) != payload['pcb_sha256']:
        raise ValueError('PCB changed before the outline could be applied; review again')
    design = adsk.fusion.Design.cast(_app.activeProduct)
    bname = payload['board_name']
    container = _find_pcb_container_occurrence(design.rootComponent, bname)
    if not container:
        raise ValueError('No linked PCB container found')
    component = container.component
    protected = [(occ, occ.transform2.copy()) for occ in _leaves(container.childOccurrences)
                 if _attr(occ, 'kicad_uuid')]
    poses_before = _core()._fusion_map(_extract_pcb_state(payload))
    old_solids = []
    for occ in _leaves(container.childOccurrences):
        if _is_substrate(occ, bname) or _is_board_layer(occ, bname):
            old_solids.append(occ)
    if not old_solids:
        raise ValueError('Cannot identify the linked PCB substrate; no geometry was changed')
    # Changing a shared component would affect every instance.
    if design.rootComponent.allOccurrencesByComponent(component).count != 1:
        raise ValueError('The PCB component has several instances; use a separate board document')
    sketches = [sk for sk in component.sketches
                if not _attr(sk, 'sync_history') and
                (_attr(sk, 'sync_outline') or _attr(sk, 'sync_selected_outline'))]
    snapshots = []
    for sk in sketches:
        snapshots.append((sk, sk.name, sk.isVisible, {
            key: _attr(sk, key).value if _attr(sk, key) else None
            for key in ('sync_outline', 'sync_selected_outline', 'sync_history')}))
    visible = [(occ, occ.isLightBulbOn) for occ in old_solids]
    prev_opts_attr = _attr(container, 'kicad_export_opts')
    prev_opts_val = prev_opts_attr.value if prev_opts_attr else None
    _capture_pending_positions(design)
    staging = component.occurrences.addNewComponent(adsk.core.Matrix3D.create())
    new_sketch = None
    try:
        staging.component.name = bname+'_Substrate_Update'
        options = _app.importManager.createSTEPImportOptions(payload['board_step_file'])
        if not _app.importManager.importToTarget(options, staging.component):
            raise RuntimeError('Fusion could not import the updated board solid')
        solids = _leaves(staging.childOccurrences)
        if not solids:
            raise RuntimeError('Updated STEP contains no PCB solid')
        for occ in solids:
            role_val = 'pcb_substrate' if _is_substrate(occ, bname) else 'pcb_layer'
            occ.attributes.add(ATTR_GROUP, 'kicad_role', role_val)
            (occ.nativeObject or occ).attributes.add(ATTR_GROUP, 'kicad_role', role_val)
        if payload.get('export_opts') is not None:
            container.attributes.add(ATTR_GROUP, 'kicad_export_opts', json.dumps(payload['export_opts']))
        if _core().sha256_file(pcb) != payload['pcb_sha256']:
            raise ValueError('PCB changed during Fusion import; no outline update committed')
        # Keep mounting marker positions, including independent pending Fusion edits.
        interface = dict(payload['interface'])
        markers = []
        for sk, _, _, _ in snapshots:
            for circle in sk.sketchCurves.sketchCircles:
                uid = _attr(circle, 'kicad_uuid')
                ref = _attr(circle, 'kicad_ref')
                if uid:
                    point = sk.sketchToModelSpace(circle.centerSketchPoint.geometry)
                    markers.append(dict(uuid=uid.value, ref=ref.value if ref else '',
                                        x_mm=point.x*10, y_mm=-point.y*10, drill_mm=circle.radius*20))
        interface['mounting_holes'] = markers
        stamp = time.strftime('%Y%m%d_%H%M%S')+'_'+str(time.time_ns())[-6:]
        for sk, name, _, attributes in snapshots:
            sk.name = name+'_Previous_'+stamp
            sk.isVisible = False
            for key in ('sync_outline', 'sync_selected_outline'):
                _del_attr(sk, key)
            sk.attributes.add(ATTR_GROUP, 'sync_history', stamp)
        result = _create_interface_sketch(interface, container)
        new_sketch = next(sk for sk in component.sketches if sk.name == result['sketch_name'])
        for occ in old_solids:
            occ.attributes.add(ATTR_GROUP, 'sync_history', stamp)
            (occ.nativeObject or occ).attributes.add(ATTR_GROUP, 'sync_history', stamp)
            occ.isLightBulbOn = False
        # Some imported STEP occurrences keep a separate initial position. Reapply
        # the authoritative assembly-context transforms after all import/sketch features.
        # Obtain fresh proxies: imports invalidate cached assembly-context transforms.
        fresh = {_attr(occ, 'kicad_uuid').value: occ
                 for occ in _leaves(container.childOccurrences)
                 if _attr(occ, 'kicad_uuid')}
        for previous, transform in protected:
            uid = _attr(previous, 'kicad_uuid').value
            occ = fresh[uid]
            occ.transform2 = transform
        # Leave pre-existing uncaptured positions pending. Adding a snapshot here
        # can recompute Ground-to-Parent placements and undo the just-restored pose.
        state = _extract_pcb_state(payload)
        poses_after = _core()._fusion_map(state)
        if set(poses_before) != set(poses_after):
            raise RuntimeError('Linked component identities changed during outline import; update rolled back')
        drift = [before.get('kicad_ref', uid)+': '+str({
                    key: (before.get(key), poses_after[uid].get(key))
                    for key in ('full_path_name', 'kx_mm', 'ky_mm', 'yaw_deg', 'z_mm')
                    if before.get(key) != poses_after[uid].get(key)})
                 for uid, before in poses_before.items()
                 if _core()._occ_changed(before, poses_after[uid], .001, .01)
                 or before.get('full_path_name') != poses_after[uid].get('full_path_name')]
        if drift:
            raise RuntimeError('Fusion placement changed; update rolled back. '+ '; '.join(drift))
        if not state['pcb_outline'].get('primitives'):
            raise RuntimeError('Updated PCB substrate was not detected; update rolled back')
        actual = (state.get('interface_outline') or {}).get('primitives', [])
        if _core()._edge_signature(actual) != _core()._edge_signature(interface['edge_primitives']):
            raise RuntimeError('Fusion interface sketch does not match the received KiCad outline')
        return dict(ok=True, outline_updated=True, previous_substrate_retained=True,
                    pcb_outline=state['pcb_outline'], interface_outline=state['interface_outline'],
                    board_layers=state.get('board_layers'))
    except Exception:
        if new_sketch is not None: new_sketch.deleteMe()
        staging.deleteMe()
        if prev_opts_val is None:
            _del_attr(container, 'kicad_export_opts')
        else:
            container.attributes.add(ATTR_GROUP, 'kicad_export_opts', prev_opts_val)
        for occ, was_visible in visible:
            for target in (occ, occ.nativeObject or occ):
                _del_attr(target, 'sync_history')
            occ.isLightBulbOn = was_visible
        for sk, name, was_visible, attributes in snapshots:
            sk.name = name; sk.isVisible = was_visible
            for key, value in attributes.items():
                _del_attr(sk, key)
                if value is not None: sk.attributes.add(ATTR_GROUP, key, value)
        for occ, transform in protected:
            occ.transform2 = transform
        raise


def _placement_handle(occ, container, linked, ref):
    """The occurrence to move so that `occ` moves. A STEP import puts each footprint's bodies in an
    occurrence that is Ground to Parent; Fusion drops a pose set on it at the next recompute or
    position capture, so move its nearest free ancestor instead."""
    handle = occ
    while getattr(handle, 'isGroundToParent', False):
        parent = getattr(handle, 'assemblyContext', None)
        if parent is None or parent.fullPathName == container.fullPathName or any(
                other.fullPathName.startswith(parent.fullPathName + '+') and other.fullPathName != occ.fullPathName
                for other in linked):
            raise ValueError(ref + ' is fixed to a component shared with other parts (Ground to Parent). '
                             'Turn off Ground to Parent on its footprint in Fusion, then receive again.')
        handle = parent
    return handle


def _apply_placements(payload):
    if _ui.activeCommand != 'SelectCommand':
        raise ValueError('Finish the current Fusion command before receiving changes')
    design = adsk.fusion.Design.cast(_app.activeProduct)
    container = _find_pcb_container_occurrence(design.rootComponent,payload['board_name'])
    if not container: raise ValueError('No linked PCB container found')
    occurrences = _leaves(container.childOccurrences)
    by_id = {}
    for o in occurrences:
        a = _attr(o, 'kicad_uuid')
        if a:
            if a.value in by_id: raise ValueError('Duplicate linked occurrence UUID')
            by_id[a.value] = o
    markers = {}
    for sk in container.component.sketches:
        if not _attr(sk, 'sync_outline'): continue
        for c in sk.sketchCurves.sketchCircles:
            a = _attr(c, 'kicad_uuid')
            if a: markers[a.value] = c
    inverse = container.transform2.copy(); inverse.invert()
    planned = []
    for change in payload['changes']:
        o = by_id.get(change['uuid'])
        if not o:
            marker = markers.get(change['uuid'])
            if not marker: raise ValueError('Linked occurrence missing: '+change['ref'])
            before = marker.centerSketchPoint.geometry.copy()
            target = adsk.core.Point3D.create(change['kx_mm']/10,-change['ky_mm']/10,before.z)
            planned.append(('marker',marker,before,target)); continue
        handle = _placement_handle(o, container, by_id.values(), change['ref'])
        if o.isGrounded or handle.isGrounded: raise ValueError(change['ref']+' is grounded; unground it before receiving changes')
        before = o.transform2.copy()
        local = _multiply(inverse,before)
        current = _matrix_to_kicad_pose(local)
        delta = math.radians(change['yaw_deg']-current['yaw_deg'])
        rotation = adsk.core.Matrix3D.create()
        rotation.setToRotation(delta,adsk.core.Vector3D.create(0,0,1),adsk.core.Point3D.create(0,0,0))
        target = _multiply(rotation,local)
        target.setCell(0,3,change['kx_mm']/10); target.setCell(1,3,-change['ky_mm']/10)
        target = _multiply(container.transform2,target)
        if handle is not o:
            # Move the parent by the same world-space change; the linked body follows it.
            inverse_before = before.copy(); inverse_before.invert()
            handle_before = handle.transform2.copy()
            planned.append(('occ',handle,handle_before,_multiply(_multiply(target,inverse_before),handle_before)))
        else:
            planned.append(('occ',o,before,target))
    def verify(reason):
        # Joints can reject/move an occurrence or its neighbors.
        actual = {o['kicad_uuid']:o for o in _extract_pcb_state(payload)['occurrences'] if o.get('kicad_uuid')}
        for change in payload['changes']:
            a = actual.get(change['uuid'])
            if not a or math.hypot(a['kx_mm']-change['kx_mm'],a['ky_mm']-change['ky_mm']) > .01 or abs(_core().model.angle(a['yaw_deg']-change['yaw_deg'])) > .2:
                raise RuntimeError(reason+': '+change['ref'])
    applied = []
    try:
        for kind,obj,before,target in planned:
            applied.append((kind,obj,before))
            if kind == 'occ': obj.transform2 = target
            else: obj.centerSketchPoint.move(obj.centerSketchPoint.geometry.vectorTo(target))
        verify('Fusion constraints prevented the requested placement')
        # Capture the received positions. Left pending, Fusion drops them at the next Move or
        # recompute and the part snaps back to where it was before the receive.
        _capture_pending_positions(design)
        verify('Capturing the position in Fusion moved the part; receive rolled back')
        return dict(ok=True,updated_count=len(applied))
    except Exception:
        for kind,obj,before in reversed(applied):
            if kind == 'occ': obj.transform2 = before
            else: obj.centerSketchPoint.move(obj.centerSketchPoint.geometry.vectorTo(before))
        raise


def _ui_theme():
    """Fusion's colour theme for the panel: "light", "dark" or "darkblue" (the panel CSS has a set for each)."""
    try:
        theme = _app.preferences.generalPreferences.activeUserInterfaceTheme
        themes = adsk.core.UserInterfaceThemes
        return {themes.DarkBlueUserInterfaceTheme: "darkblue", themes.DarkGrayUserInterfaceTheme: "dark"}.get(theme, "light")
    except Exception:
        return "light"


def _sync_theme():
    """Main thread: give the open panel Fusion's theme if it changed. Returns the theme and whether it's open."""
    global _theme_sent, _panel_open
    palette = _ui.palettes.itemById(PALETTE_ID) if _ui else None
    _panel_open = bool(palette and palette.isVisible)
    theme = _ui_theme()
    if _panel_open and theme != _theme_sent:
        _theme_sent = theme
        palette.sendInfoToHTML('theme', theme)
    return dict(ok=True, theme=theme, panel_open=_panel_open)


class _CommandTerminated(adsk.core.ApplicationCommandEventHandler):
    def notify(self, args):
        try: _sync_theme()
        except Exception: pass


def _publish(data, visible=False):
    global _palette_data, _theme_sent, _panel_open
    _palette_data = data
    palette = _ui.palettes.itemById(PALETTE_ID)
    if not palette and visible:
        url = (Path(__file__).resolve().parent/'sync-panel.html').as_uri() + '?theme=' + _ui_theme()
        palette = _ui.palettes.add(PALETTE_ID,'KiCad ↔ Fusion',url,True,True,True,480,620)
        palette.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateRight
        handler = _PaletteHandler(); palette.incomingFromHTML.add(handler); _ui_handlers.append(handler)
    if palette:
        if visible: palette.isVisible = True; _panel_open = True
        _theme_sent = _ui_theme()
        palette.sendInfoToHTML('state',json.dumps(dict(data,theme=_theme_sent)))


def _missing_state(path):
    return dict(ok=True,status='pcb_file_not_found',pcb_file=path,
                message='The linked PCB is no longer at this location. If the project folder was moved, '
                        'use Locate PCB… to point to it (keep its .fusion-sync folder beside it).')


def _relocate():
    """Point the active document at its PCB after the project folder moved."""
    info = _get_active_pcb_info(); old = info.get('pcb_file')
    if not old: raise ValueError('Import or link a PCB first')
    dlg = _ui.createFileDialog(); dlg.title='Locate '+Path(old).name; dlg.filter='KiCad PCB Files (*.kicad_pcb)'
    if dlg.showOpen() != adsk.core.DialogResults.DialogOK: return None
    new = Path(dlg.filename).resolve()
    if new.name != Path(old).name:
        raise ValueError('This document is linked to '+Path(old).name+'. Choose that file in its new folder.')
    try: baseline = _core()._read_link(new)
    except ValueError:
        raise ValueError('No sync data for this board there. Move the .fusion-sync folder from the old location next to the PCB, then try again.')
    design = adsk.fusion.Design.cast(_app.activeProduct); root = design.rootComponent
    container = _find_pcb_container_occurrence(root, new.stem)
    tagged = set()
    for occ in _leaves(container.childOccurrences if container else root.occurrences):
        a = _attr(occ, 'kicad_uuid')
        if a: tagged.add(a.value)
    if tagged and not tagged & set(baseline['kicad']['footprints']):
        raise ValueError('That file is a different board: none of the linked components exist in it.')
    for target in (root, container):
        if target: target.attributes.add(ATTR_GROUP, 'kicad_pcb_path', str(new))
    return str(new)


def _refresh(visible=False, desired_layers=None):
    global _last_watch_signature
    info = _get_active_pcb_info()
    path = info.get('pcb_file')
    if not path:
        data = dict(ok=True,status='unlinked',message='Import a PCB to start synchronization.')
    elif not Path(path).is_file():
        data = _missing_state(path)
    else:
        data = _core_call('diff_fusion_to_kicad',path,desired_layers=desired_layers)
        data['last_sync'] = _core()._read_link(Path(path))['linked_at']
        _last_watch_signature = (path,_core().sha256_file(Path(path)))
    if data.get('status') in ('unlinked','pcb_file_not_found'): _last_watch_signature = None
    _publish(data,visible)
    return data


def _poll_changes():
    global _last_watch_signature
    if _busy or _ui.activeCommand != 'SelectCommand': return
    try:
        global _watch_path
        path = _get_active_pcb_info().get('pcb_file')
        _watch_path = path if path and Path(path).is_file() else None
        if not _watch_path:
            # Switched to a document without a board, or the board's folder moved: don't keep showing the last one.
            wanted = 'pcb_file_not_found' if path else 'unlinked'
            if _palette_data.get('status') not in (wanted,'exporting'): _refresh(False)
            return
        signature = (path,_core().sha256_file(Path(path)))
        if signature != _last_watch_signature:
            # A second stable observation avoids processing a partially written save.
            previous = _last_notification.get('pending')
            _last_notification['pending'] = signature
            if previous != signature: return
            data = _refresh(False)
            if data.get('incoming') or data.get('conflicts') or data.get('unsupported'):
                if _last_notification.get(path) != signature[1]:
                    _publish(data,True)
                    _last_notification[path] = signature[1]
    except Exception as exc:
        key = str(exc)
        if _last_notification.get('error') != key:
            _last_notification['error'] = key
            _publish(dict(ok=False,error=key),True)


def _enqueue(req):
    _cmd_queue.put((req,None))
    _app.fireCustomEvent(CUSTOM_EVENT_ID,'{}')


def _watch_loop():
    while not _stop_event.wait(2):
        try:
            # Reading a large board takes seconds; do it here so the check on Fusion's UI thread is instant.
            if _watch_path and not _busy: _core()._board_parsed(Path(_watch_path))
        except Exception: pass
        if not _poll_pending.is_set():
            _poll_pending.set()
            _enqueue(dict(command='poll'))
        if _panel_open:
            _enqueue(dict(command='theme'))


def _start_export(path, mode, expected_sha=None, receive_options=None, export_options=None):
    global _busy
    if _busy: raise ValueError('An export is already running')
    _busy = True
    document = _app.activeDocument
    _publish(dict(ok=True,status='exporting',message='Exporting saved KiCad geometry…'),True)
    export_opts = {k: bool(v) for k, v in (export_options or {}).items()
                   if k in ('include_silkscreen', 'include_pads', 'include_soldermask', 'include_tracks', 'include_zones')}
    def work():
        try:
            with _core()._board_lock(Path(path).resolve()):
                result = ((_core().export_board_substrate(path, **export_opts) if export_opts
                           else _core().export_board_substrate(path)) if mode == 'outline'
                          else (_core().export_kicad_pcb(path, force=True, **export_opts) if any(export_opts.values())
                                else _core().export_kicad_pcb(path, force=True)))
            if expected_sha and result['pcb_sha256'] != expected_sha: raise ValueError('PCB changed since review; review it again')
            result.update(mode=mode,document=document,receive_options=receive_options or {})
            # Keep the Fusion document object on the queue, never call its API here.
            if not _stop_event.is_set(): _enqueue(dict(command='export_finished',payload=result))
        except Exception as exc:
            if not _stop_event.is_set(): _enqueue(dict(command='export_failed',payload=dict(error=str(exc))))
    threading.Thread(target=work,daemon=True).start()


def _finish_export(payload):
    global _busy
    _busy = False
    if _app.activeDocument != payload['document']:
        raise ValueError('Active document changed during export; return to the intended document and retry')
    if _ui.activeCommand != 'SelectCommand':
        raise ValueError('Export finished. Finish your current Fusion command, then retry the update.')
    if _core().sha256_file(Path(payload['pcb_file'])) != payload['pcb_sha256']:
        raise ValueError('PCB changed during export; review again')
    if payload['mode'] == 'outline':
        result = _core_call('update_from_kicad', payload['pcb_file'], prepared_outline=payload,
                            expected_sha=payload['pcb_sha256'], **payload.get('receive_options', {}))
        if not result.get('ok'):
            raise ValueError(result.get('error', 'Could not receive board outline'))
        return _refresh(True)
    if payload['mode'] == 'rebuild':
        diff = _core_call('diff_fusion_to_kicad',payload['pcb_file'])
        if _core()._rebuild_blocked(diff) or diff['conflicts']:
            raise ValueError('Fusion changed during export; send or undo those changes before rebuilding')
    result = _import_board(payload,replace=payload['mode']=='rebuild')
    if not result.get('ok'): return result
    linked = _core_call('link_fusion_pcb',payload['pcb_file'])
    if not linked.get('ok'): raise RuntimeError(linked.get('error','Could not link imported geometry'))
    if payload.get('warning'): _ui.messageBox(payload['warning'])  # e.g. footprints without a 3D model
    return _refresh(True)


def _run_action(action, data=None):
    data = data or {}
    if _busy: raise ValueError('Wait for the current export to finish')
    has_layer_opts = any(k in data for k in ('include_silkscreen', 'include_pads', 'include_soldermask'))
    desired_layers = data if has_layer_opts else None
    if action == 'ready':
        if _palette_data.get('status') == 'unlinked' and _get_active_pcb_info().get('pcb_file'):
            return _refresh(False)
        return _publish(_palette_data)
    if action == 'relocate':
        return _refresh(True) if _relocate() else None
    if action == 'import':
        linked = _get_active_pcb_info().get('pcb_file')
        if linked:
            raise ValueError('This document already holds '+Path(linked).name+'. Use Receive or Rebuild geometry to update it, '
                             'or switch to another Fusion document to import a different board.')
        dlg = _ui.createFileDialog(); dlg.title='Select saved KiCad PCB'; dlg.filter='KiCad PCB Files (*.kicad_pcb)'
        if dlg.showOpen() == adsk.core.DialogResults.DialogOK: _start_export(dlg.filename,'import',export_options=data)
        return
    if action == 'check': return _refresh(True, desired_layers=desired_layers)
    info = _get_active_pcb_info(); path = info.get('pcb_file')
    if not path: raise ValueError('Import or link a PCB first')
    if not Path(path).is_file():
        _publish(_missing_state(path),True); return
    if action == 'use_outline':
        if _ui.activeSelections.count != 1: raise ValueError('Select one board-local outline sketch first')
        sketch=adsk.fusion.Sketch.cast(_ui.activeSelections.item(0).entity)
        if not sketch: raise ValueError('Select a sketch from the Fusion browser')
        design=adsk.fusion.Design.cast(_app.activeProduct)
        container=_find_pcb_container_occurrence(design.rootComponent,Path(path).stem)
        component=container.component if container else design.rootComponent
        native=sketch.nativeObject or sketch
        if native.parentComponent != component: raise ValueError('Outline sketch must belong directly to the linked PCB container')
        for other in component.sketches:
            _del_attr(other, 'sync_selected_outline')
        native.attributes.add(ATTR_GROUP, 'sync_selected_outline','yes')
        return _refresh(True, desired_layers=desired_layers)
    if action == 'highlight':
        design = adsk.fusion.Design.cast(_app.activeProduct)
        container = _find_pcb_container_occurrence(design.rootComponent,Path(path).stem)
        _ui.activeSelections.clear()
        for o in _leaves(container.childOccurrences):
            attr=_attr(o, 'kicad_ref')
            if attr and attr.value == data.get('ref'): _ui.activeSelections.add(o)
        return
    # Changes must be based on the board/path/hash actually shown in the panel.
    if data.get('pcb_file') and Path(data['pcb_file']).resolve() != Path(path).resolve():
        raise ValueError('Active board changed; check for changes again')
    preview = _core_call('diff_fusion_to_kicad',path,desired_layers=desired_layers)
    if data.get('pcb_sha256') and preview['pcb_sha256'] != data['pcb_sha256']:
        raise ValueError('KiCad changed since the displayed preview; check for changes again')
    if action in ('push','update','rebuild','rollback'):
        if _ui.activeCommand != 'SelectCommand': raise ValueError('Finish the current Fusion command first')
        if action == 'rollback':
            msg='Restore the latest PCB snapshot? Current contents will be saved as a recovery copy. Reload the file in KiCad afterward.'
        elif action == 'rebuild':
            if _core()._rebuild_blocked(preview) or preview['conflicts']:
                raise ValueError('Send or undo Fusion changes before rebuilding')
            msg='Rebuild the complete board geometry from saved KiCad? Previous geometry stays hidden. External joints and projected faces may need reattachment.'
        else:
            msg=preview['summary_text']+'\n\n'+('Send selected changes to the saved PCB? Reload in KiCad afterward and run DRC.' if action=='push' else 'Receive selected KiCad changes, including the board outline / 3D layers? Component occurrences are retained; references to replaced board faces may need reattachment.')
        if _ui.messageBox(msg,'Review synchronization',adsk.core.MessageBoxButtonTypes.YesNoButtonType) != adsk.core.DialogResults.DialogYes:
            return
        refs = data.get('refs')
        if action == 'rebuild': return _start_export(path,'rebuild',preview['pcb_sha256'],export_options=data)
        if action == 'rollback': result=_core_call('rollback_kicad_pcb',path)
        elif action == 'push':
            result=_core_call('push_fusion_to_kicad',path,refs=refs,resolution=data.get('resolution'),
                              include_outline=data.get('include_outline',True),expected_sha=preview['pcb_sha256'])
        else:
            selected = [i for i in preview['incoming'] if not refs or i['ref'] in refs]
            if any(i['kind'] in ('outline', 'thickness', 'board_layers') for i in selected):
                return _start_export(path, 'outline', preview['pcb_sha256'],
                                     dict(refs=refs, resolution=data.get('resolution')),
                                     export_options=data)
            result=_core_call('update_from_kicad',path,refs=refs,resolution=data.get('resolution'),expected_sha=preview['pcb_sha256'])
        if not result.get('ok'): raise ValueError(result.get('error','Synchronization failed'))
        if result.get('message'): _ui.messageBox(result['message'],'KiCad ↔ Fusion')
        return _refresh(True)


class _PaletteHandler(adsk.core.HTMLEventHandler):
    def notify(self,args):
        if args.action == 'theme':
            args.returnData = _ui_theme()
            return
        try:
            _run_action(args.action,json.loads(args.data or '{}'))
            args.returnData='OK'
        except Exception as exc:
            _publish(dict(_palette_data,ok=False,error=str(exc)),True)
            args.returnData=str(exc)


class _CommandCreated(adsk.core.CommandCreatedEventHandler):
    def __init__(self,action): super().__init__(); self.action=action
    def notify(self,args):
        h=_CommandExecute(self.action); args.command.execute.add(h); _ui_handlers.append(h)


class _CommandExecute(adsk.core.CommandEventHandler):
    def __init__(self,action): super().__init__(); self.action=action
    def notify(self,args):
        # Defer until this toolbar command has ended, so receive/rebuild can run safely.
        _enqueue(dict(command='ui_action',payload=dict(action=self.action)))


def _register_ui_buttons():
    panel=_ui.allToolbarPanels.itemById('SolidScriptsAddinsPanel')
    for cid,(label,action) in COMMANDS.items():
        control=panel.controls.itemById(cid) if panel else None
        if control: control.deleteMe()
        old=_ui.commandDefinitions.itemById(cid)
        if old: old.deleteMe()
        definition=_ui.commandDefinitions.addButtonDefinition(cid,label,label)
        handler=_CommandCreated(action); definition.commandCreated.add(handler); _ui_handlers.append(handler)
        if panel:
            control=panel.controls.addCommand(definition)
            control.isPromoted=(action=='check')


def _unregister_ui_buttons():
    panel=_ui.allToolbarPanels.itemById('SolidScriptsAddinsPanel')
    for cid in COMMANDS:
        if panel:
            control=panel.controls.itemById(cid)
            if control: control.deleteMe()
        definition=_ui.commandDefinitions.itemById(cid)
        if definition: definition.deleteMe()
    palette=_ui.palettes.itemById(PALETTE_ID)
    if palette: palette.deleteMe()


class _BridgeEventHandler(adsk.core.CustomEventHandler):
    def notify(self,args):
        while not _cmd_queue.empty():
            req,response=_cmd_queue.get_nowait()
            try:
                if req.get('command')=='ui_action':
                    _run_action(req['payload']['action']); result=dict(ok=True)
                elif req.get('_deadline', float('inf')) < time.monotonic():
                    result=dict(ok=False,error='Request expired before execution; no action taken')
                else: result=_execute_on_main_thread(req)
            except Exception as exc:
                result=dict(ok=False,error=str(exc))
                if response is None: _publish(dict(_palette_data,ok=False,error=str(exc)),True)
                if req.get('command') in ('export_finished', 'export_failed'):
                    _ui.messageBox(str(exc), 'KiCad receive failed')
            if response is not None: response.put(result)


class _HTTPHandler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def _send_json(self,data,status=200):
        raw=json.dumps(data).encode()
        self.send_response(status); self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw))); self.end_headers()
        try: self.wfile.write(raw)
        except (BrokenPipeError,ConnectionResetError): pass
    def do_GET(self): self._dispatch(dict(command='status'))
    def do_POST(self):
        if self.headers.get('Origin'):
            self._send_json(dict(ok=False,error='Browser-origin bridge requests are not accepted'),403)
            return
        try:
            length=int(self.headers.get('Content-Length','0'))
            if length<0 or length>8*1024*1024: raise ValueError('Invalid request size')
            request=json.loads(self.rfile.read(length))
            if not isinstance(request,dict): raise ValueError('Expected JSON object')
            self._dispatch(request)
        except (ValueError,TypeError) as exc: self._send_json(dict(ok=False,error=str(exc)),400)
    def _dispatch(self,request):
        request['_deadline']=time.monotonic()+115
        response=queue.Queue(); _cmd_queue.put((request,response)); _app.fireCustomEvent(CUSTOM_EVENT_ID,'{}')
        try: self._send_json(response.get(timeout=120))
        except queue.Empty: self._send_json(dict(ok=False,error='Fusion did not respond; finish active commands and check state before retrying'),504)


def _cleanup_previous_instances(context):
    """Fusion may reload a module after a partial startup without calling its stop hook."""
    this_file = Path(__file__).resolve()
    for module in list(sys.modules.values()):
        filename = getattr(module, '__file__', None)
        if not filename or Path(filename).resolve() != this_file or module is sys.modules.get(__name__):
            continue
        previous_stop = getattr(module, 'stop', None)
        if previous_stop:
            previous_stop(context)
    # Recover a server left behind when Fusion replaced the module's globals.
    for thread in threading.enumerate():
        target = getattr(thread, '_target', None)
        server = getattr(target, '__self__', None)
        if isinstance(server, HTTPServer) and server.server_address == (HOST, PORT):
            server.shutdown(); server.server_close()
        globals_ = getattr(target, '__globals__', {})
        filename = globals_.get('__file__')
        if getattr(target, '__name__', None) == '_watch_loop' and filename and Path(filename).resolve() == this_file:
            event = globals_.get('_stop_event')
            if event: event.set()
            thread.join(timeout=3)
    try: _app.unregisterCustomEvent(CUSTOM_EVENT_ID)
    except Exception: pass
    palette = _ui.palettes.itemById(PALETTE_ID)
    if palette: palette.deleteMe()


def run(context):
    global _app,_ui,_custom_event,_event_handler,_server,_server_thread,_watch_thread,_command_terminated
    try:
        _app=adsk.core.Application.get(); _ui=_app.userInterface
        _cleanup_previous_instances(context)
        # Core imports are cached independently of Fusion's add-in module.
        import importlib
        core = _core()
        importlib.reload(core.model)
        importlib.reload(core)
        _stop_event.clear(); _poll_pending.clear()
        _event_handler=_BridgeEventHandler(); _custom_event=_app.registerCustomEvent(CUSTOM_EVENT_ID)
        _custom_event.add(_event_handler); _register_ui_buttons()
        _command_terminated=_CommandTerminated(); _ui.commandTerminated.add(_command_terminated)
        _server=HTTPServer((HOST,PORT),_HTTPHandler)
        _server_thread=threading.Thread(target=_server.serve_forever,daemon=True); _server_thread.start()
        _watch_thread=threading.Thread(target=_watch_loop,daemon=True); _watch_thread.start()
    except Exception:
        if _ui: _ui.messageBox('KiCadFusionSync failed to start:\n'+traceback.format_exc())


def stop(context):
    global _server,_custom_event,_command_terminated
    _stop_event.set()
    if _command_terminated and _ui:
        try: _ui.commandTerminated.remove(_command_terminated)
        except Exception: pass
        _command_terminated=None
    if _watch_thread: _watch_thread.join(timeout=3)
    if _server:
        _server.shutdown(); _server.server_close(); _server=None
    if _ui: _unregister_ui_buttons()
    if _custom_event: _app.unregisterCustomEvent(CUSTOM_EVENT_ID); _custom_event=None
    _ui_handlers.clear()
