"""Universal, zero-dependency KiCad 10+ <-> Autodesk Fusion 360 Co-Design Engine.

Works with ANY `.kicad_pcb` file anywhere on macOS without requiring a workspace config.
All sync metadata, exported STEP/DXF artifacts, and rollback snapshots are stored cleanly
next to the target `.kicad_pcb` file under `<pcb_dir>/.fusion-sync/`.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

# Ports checked for live Fusion 360 Add-In bridge:
# 18766 = standalone KiCadFusionSync Add-In
FUSION_BRIDGE_PORTS = (18766,)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def find_kicad_cli() -> str:
    """Locate kicad-cli on macOS."""
    candidates = [
        os.environ.get("KICAD_CLI", ""),
        "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
        str(Path.home() / "Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"),
        shutil.which("kicad-cli") or "",
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise FileNotFoundError(
        "kicad-cli not found. Please install KiCad 10+ in /Applications/KiCad/KiCad.app or set $KICAD_CLI."
    )


def call_fusion_bridge(
    action: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Call the running Fusion 360 Add-In HTTP bridge on localhost (port 18766)."""
    import socket

    req_body = json.dumps({
        "action": action,
        "command": action,
        "payload": payload or {},
    }).encode("utf-8")

    last_err = None
    for port in FUSION_BRIDGE_PORTS:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                pass
        except OSError as e:
            last_err = e
            continue

        url = f"http://127.0.0.1:{port}/"
        req = urllib.request.Request(
            url,
            data=req_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                data = json.loads(raw)
                if isinstance(data, dict):
                    data.setdefault("connected", True)
                    data.setdefault("bridge_port", port)
                return data
        except urllib.error.URLError as e:
            last_err = e
            continue
        except Exception as e:
            last_err = e
            continue

    return {
        "connected": False,
        "ok": False,
        "error": (
            f"Fusion 360 Add-In bridge not reachable on 127.0.0.1:{FUSION_BRIDGE_PORTS} ({last_err}). "
            "In Fusion 360, open Utilities -> ADD-INS (Shift+S), select 'KiCadFusionSync', and click Run."
        ),
    }


def _normalize_angle_deg(angle: float) -> float:
    a = (angle + 180.0) % 360.0 - 180.0
    if abs(a + 180.0) < 1e-6:
        a = 180.0
    if abs(a) < 1e-6:
        a = 0.0
    return round(a, 2)


def _fmt_num(val: float, decimals: int = 6) -> str:
    v = round(float(val), decimals)
    if abs(v) < 1e-9:
        v = 0.0
    s = f"{v:.{decimals}f}".rstrip("0").rstrip(".")
    return s or "0"


def get_sync_dir_for_pcb(pcb_path: Path) -> Path:
    """Return `<pcb_folder>/.fusion-sync` directory for storing STEP, link state, and rollback snapshots."""
    sync_dir = pcb_path.parent / ".fusion-sync"
    sync_dir.mkdir(parents=True, exist_ok=True)
    return sync_dir


def resolve_pcb_path(pcb_path_or_none: str | Path | None = None) -> Path:
    """Resolve the target `.kicad_pcb` path explicitly, or auto-detect from the active Fusion 360 document."""
    if pcb_path_or_none:
        p = Path(pcb_path_or_none).expanduser().resolve()
        if p.is_dir():
            pcbs = sorted(p.glob("*.kicad_pcb"))
            if not pcbs:
                raise FileNotFoundError(f"No .kicad_pcb file found in directory: {p}")
            if len(pcbs) != 1:
                raise ValueError("Multiple PCB files found; choose a file explicitly")
            return pcbs[0]
        if p.is_file():
            return p
        raise FileNotFoundError(f"KiCad PCB file not found: {p}")

    # Query the active Fusion document for its stamped kicad_pcb_path attribute
    state = call_fusion_bridge("get_active_pcb_info", payload={}, timeout=15.0)
    if state.get("connected"):
        stamped = state.get("pcb_file") or ""
        if stamped and Path(stamped).is_file():
            return Path(stamped).resolve()

    # Check current working directory for a .kicad_pcb
    cwd_pcbs = sorted(Path.cwd().glob("*.kicad_pcb"))
    if len(cwd_pcbs) == 1:
        return cwd_pcbs[0].resolve()

    raise ValueError(
        "Could not auto-detect a linked .kicad_pcb file. "
        "Pass the path explicitly (e.g., `kicad-fusion-sync diff /path/to/board.kicad_pcb`) "
        "or click 'KiCad: Import & Link PCB...' in Fusion 360 first."
    )


from contextlib import contextmanager
import tempfile
from . import model
from .sexpr import parse, canonical

parse_kicad_edge_cuts = model.parse_edges
parse_all_kicad_footprints = model.parse_footprints
_patch_footprint_in_pcb_text = model.patch_footprint
_replace_edge_cuts_in_pcb_text = model.replace_edges
_edge_signature = model.edge_signature


def _atomic_write(path, text, expected_sha=None):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix='.'+path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text); f.flush(); os.fsync(f.fileno())
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        if expected_sha is not None and sha256_file(path) != expected_sha:
            raise RuntimeError('PCB changed during synchronization; no changes written. Review again.')
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def _json_write(path, data):
    _atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False)+'\n')


@contextmanager
def _board_lock(pcb):
    import fcntl
    lock = get_sync_dir_for_pcb(pcb) / (pcb.stem+'.lock')
    with lock.open('a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another synchronization is running for this PCB')
        try: yield
        finally: fcntl.flock(f, fcntl.LOCK_UN)


_state_cache = {}
_state_lock = threading.Lock()


def _state_from_text(text, root=None):
    root = root or parse(text)
    if root.kind != 'kicad_pcb': raise ValueError('Expected a KiCad PCB file')
    general = root.child('general')
    edges = model.parse_edges(text, root)
    state = dict(footprints={fp['uuid'] or fp['ref']: fp for fp in model.parse_footprints(text, root)},
                 edges=edges['edge_primitives'],
                 thickness_mm=float(general.get('thickness', [1.6])[0]) if general else 1.6)
    return state, edges['outline_bbox_mm']


def _remember_state(sha, state, bbox):
    # Two entries: the board being worked on, and its previous version during a push.
    while len(_state_cache) >= 2: _state_cache.pop(next(iter(_state_cache)))
    _state_cache[sha] = (state, bbox)


def _board_parsed(pcb):
    """Mechanical state and outline bounding box of a saved PCB. Parsing a large board takes
    seconds, so the result is kept per file content and callers get their own copy."""
    pcb = Path(pcb)
    with _state_lock:
        raw = pcb.read_bytes()
        key = hashlib.sha256(raw).hexdigest()  # the state depends on the content only, not on where the file is
        if key not in _state_cache:
            _remember_state(key, *_state_from_text(raw.decode('utf-8')))
        return copy.deepcopy(_state_cache[key])


def _board_state(pcb):
    return _board_parsed(pcb)[0]


def extract_pcb_mechanical_interface(pcb_path):
    pcb_path = Path(pcb_path)
    b, bbox = _board_parsed(pcb_path)
    return dict(board_name=pcb_path.stem, pcb_file=str(pcb_path), pcb_sha256=sha256_file(pcb_path),
                thickness_mm=b['thickness_mm'], edge_primitives=b['edges'],
                edge_primitives_count=len(b['edges']), outline_bbox_mm=bbox,
                mounting_holes=[dict(fp, position_mm=[fp['x_mm'], fp['y_mm']]) for fp in b['footprints'].values() if fp['is_mounting_hole']],
                mechanical_components=[fp for fp in b['footprints'].values() if fp['role'] != 'component'])


def _link_path(pcb):
    return get_sync_dir_for_pcb(pcb)/(pcb.stem+'-fusion-link.json')


def _read_link(pcb):
    p = _link_path(pcb)
    if not p.is_file(): raise ValueError('Board has no sync baseline. Import or explicitly link it first.')
    data = json.loads(p.read_text())
    if data.get('schema_version') != 2:
        raise ValueError('Legacy link baseline: import/link once with this version after checking both applications.')
    if str(pcb) != data['pcb_file']:
        # The baseline is found beside the board, so a different folder means the project was moved.
        if Path(data['pcb_file']).name != pcb.name: raise ValueError('Link belongs to another PCB path')
        data['pcb_file'] = str(pcb)
    return data


def _fusion_state(pcb):
    res = call_fusion_bridge('extract_pcb_state', {'board_name': pcb.stem, 'pcb_file': str(pcb)})
    if not res.get('ok'): raise RuntimeError(res.get('error', 'Fusion bridge unavailable'))
    if res.get('kicad_pcb_path') and str(Path(res['kicad_pcb_path']).resolve()) != str(pcb):
        raise ValueError('The active Fusion document is linked to a different PCB')
    return res


def _clean_model_key(s):
    return re.sub('[^a-z0-9]', '', re.sub(r':\d+$', '', s.lower()))


def _match_fusion_occurrences_to_kicad(occs, fps):
    """Only bootstrap an untagged occurrence when its nearest match is unambiguous."""
    pairs, unmatched, used = [], [], set()
    for occ in occs:
        if occ.get('is_pcb_substrate') or occ.get('is_board_layer'): continue
        uid = occ.get('kicad_uuid')
        candidates = [f for f in fps if (f['uuid'] or f['ref']) not in used and len(f['models_3d']) == 1]
        if uid:
            candidates = [f for f in candidates if f['uuid'] == uid]
        else:
            key = _clean_model_key(occ.get('component_name', occ['name']))
            candidates = [f for f in candidates if math.hypot(occ['kx_mm']-f['expected_kx_mm'], occ['ky_mm']-f['expected_ky_mm']) < .1
                          and any(_clean_model_key(Path(m).stem) in key for m in f['models_3d'])]
        if len(candidates) != 1:
            unmatched.append(occ); continue
        fp = candidates[0]; used.add(fp['uuid'] or fp['ref'])
        pairs.append(dict(occ=occ, fp=fp, match_method='attribute' if uid else 'model_and_position'))
    return pairs, unmatched


def _fusion_map(state):
    out = {}
    for occ in state.get('occurrences', []):
        uid = occ.get('kicad_uuid')
        if uid:
            if uid in out: raise ValueError('Duplicate Fusion UUID mapping: '+uid)
            out[uid] = occ
    return out


def _effective_outline(state):
    outline = state.get('sketch_outline') if state.get('sketch_outline_modified') else state.get('pcb_outline')
    return (outline or {}).get('primitives', [])


def _normalize_layer_opts(opts=None, **kw):
    src = dict(opts or {}, **kw)
    return {
        'include_silkscreen': bool(src.get('include_silkscreen')),
        'include_pads': bool(src.get('include_pads')),
        'include_soldermask': bool(src.get('include_soldermask')),
    }


def _layer_diff_reason(fusion_layers, desired_layers):
    f = _normalize_layer_opts(fusion_layers)
    d = _normalize_layer_opts(desired_layers)
    labels = (('include_silkscreen', 'silkscreen'), ('include_pads', 'pads'), ('include_soldermask', 'soldermask'))
    return ', '.join(f"{label}: {'on' if d[k] else 'off'}" for k, label in labels if d[k] != f[k])


def link_fusion_pcb(pcb_file=None, reset_baseline_from_kicad=True):
    pcb = resolve_pcb_path(pcb_file)
    state = _fusion_state(pcb); board = _board_state(pcb)
    pairs, unmatched = _match_fusion_occurrences_to_kicad(state.get('occurrences', []), list(board['footprints'].values()))
    tags = [dict(occurrence_name=p['occ']['name'], full_path_name=p['occ'].get('full_path_name'),
                 ref=p['fp']['ref'], uuid=p['fp']['uuid'] or p['fp']['ref'], role=p['fp']['role'], value=p['fp']['value']) for p in pairs]
    res = call_fusion_bridge('tag_pcb_occurrences', dict(board_name=pcb.stem, pcb_file=str(pcb), tags=tags))
    if not res.get('ok'): return res
    if res.get('tagged_count') != len(tags): return dict(ok=False, error='Not all component UUIDs could be tagged')
    state = _fusion_state(pcb)
    data = dict(schema_version=2, pcb_file=str(pcb), board_name=pcb.stem, pcb_sha256=sha256_file(pcb),
                linked_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                kicad=board, fusion=_fusion_map(state), fusion_edges=_effective_outline(state),
                components={}, fusion_document=state.get('document_name'), pcb_container=state.get('pcb_container'))
    _json_write(_link_path(pcb), data)
    return dict(ok=True, pcb_file=str(pcb), link_file=str(_link_path(pcb)), matched_components_count=len(pairs),
                unmatched_occurrences_count=len(unmatched), tagged_in_fusion=len(tags))


def _pose_changed(a, b, pos_tol=.02, rot_tol=.2):
    return (math.hypot(a['x_mm']-b['x_mm'], a['y_mm']-b['y_mm']) >= pos_tol
            or abs(model.angle(a['rotation_deg']-b['rotation_deg'])) >= rot_tol)


def _occ_changed(a, b, pos_tol=.02, rot_tol=.2):
    return (math.hypot(a['kx_mm']-b['kx_mm'], a['ky_mm']-b['ky_mm']) >= pos_tol
            or abs(model.angle(a['yaw_deg']-b['yaw_deg'])) >= rot_tol
            or abs(a['z_mm']-b['z_mm']) >= pos_tol
            or a.get('is_flipped_z') != b.get('is_flipped_z')
            or any(abs(a.get(k, 0)-b.get(k, 0)) > .001 for k in ('r02','r12','r20','r21')))


def _target_fp(fp_base, occ_base, occ):
    rot = model.angle(fp_base['rotation_deg'] + model.angle(occ['yaw_deg']-occ_base['yaw_deg']))
    ox, oy, _ = fp_base['model_offset_xyz_mm']; s = -1 if fp_base['layer'].startswith('B.') else 1
    r = math.radians(rot)
    return dict(fp_base, x_mm=occ['kx_mm']-ox*math.cos(r)+s*oy*math.sin(r),
                y_mm=occ['ky_mm']+ox*math.sin(r)+s*oy*math.cos(r), rotation_deg=rot)


def diff_fusion_to_kicad(pcb_file=None, pos_tol_mm=.02, rot_tol_deg=.2, outline_tol_mm=.02, desired_layers=None):
    pcb = resolve_pcb_path(pcb_file); baseline = _read_link(pcb)
    start_sha = sha256_file(pcb)
    board, state = _board_state(pcb), _fusion_state(pcb)
    if sha256_file(pcb) != start_sha: raise RuntimeError('PCB changed during comparison; try again')
    current = _fusion_map(state)
    fusion_layers = _normalize_layer_opts(state.get('board_layers'))
    incoming, outgoing, conflicts, unsupported = [], [], [], []
    oldfps = baseline['kicad']['footprints']; fps = board['footprints']
    oldoccs = baseline['fusion']
    for uid in sorted(set(oldfps) | set(fps)):
        old, fp = oldfps.get(uid), fps.get(uid)
        kind = 'added' if not old else 'removed' if not fp else 'geometry' if fp['geometry_sha256'] != old['geometry_sha256'] else 'placement' if _pose_changed(fp, old, pos_tol_mm, rot_tol_deg) else None
        ob, occ = oldoccs.get(uid), current.get(uid)
        if kind:
            item = dict(uuid=uid, ref=(fp or old)['ref'], kind=kind, old=old, new=fp)
            if kind == 'placement' and not ob and not occ:
                # Fiducials, test points, logos: nothing exists in Fusion to move, so receiving just accepts it.
                item.update(no_3d_body=True, reason='placement (no 3D body in Fusion, nothing to move)')
            incoming.append(item)
        if ob and not occ:
            unsupported.append(dict(uuid=uid, ref=(fp or old)['ref'], kind='missing_occurrence',
                                    reason='Linked Fusion component was deleted; undo that, or rebuild geometry from KiCad'))
        if not ob or not occ or not old: continue
        if not _occ_changed(occ, ob, pos_tol_mm, rot_tol_deg): continue
        if abs(occ['z_mm']-ob['z_mm']) >= pos_tol_mm or occ.get('is_flipped_z') != ob.get('is_flipped_z') or any(abs(occ.get(k,0)-ob.get(k,0)) > .001 for k in ('r02','r12','r20','r21')):
            unsupported.append(dict(uuid=uid, ref=old['ref'], kind='non_planar', reason='Z movement, tilt, or side changes cannot be sent to a 2D footprint'))
            continue
        target = _target_fp(old, ob, occ)
        if kind and (kind != 'placement' or _pose_changed(target, fp, pos_tol_mm, rot_tol_deg)):
            conflicts.append(dict(uuid=uid, ref=old['ref'], reason='Changed in both KiCad and Fusion'))
        if fp and _pose_changed(target, fp, pos_tol_mm, rot_tol_deg):
            outgoing.append(dict(uuid=uid, ref=fp['ref'], value=fp['value'], role=fp['role'], locked=fp['locked'],
                old_x_mm=fp['x_mm'], old_y_mm=fp['y_mm'], old_rotation_deg=fp['rotation_deg'],
                new_x_mm=target['x_mm'], new_y_mm=target['y_mm'], new_rotation_deg=target['rotation_deg'],
                dx_mm=target['x_mm']-fp['x_mm'], dy_mm=target['y_mm']-fp['y_mm'],
                distance_mm=math.hypot(target['x_mm']-fp['x_mm'],target['y_mm']-fp['y_mm']),
                drot_deg=model.angle(target['rotation_deg']-fp['rotation_deg'])))
    incoming_outline = model.edge_signature(board['edges'], outline_tol_mm) != model.edge_signature(baseline['kicad']['edges'], outline_tol_mm)
    fusion_edges = _effective_outline(state)
    outgoing_outline = model.edge_signature(fusion_edges, outline_tol_mm) != model.edge_signature(baseline['fusion_edges'], outline_tol_mm)
    if incoming_outline: incoming.append(dict(uuid='outline', ref='Board outline', kind='outline'))
    if board['thickness_mm'] != baseline['kicad']['thickness_mm']: incoming.append(dict(uuid='thickness', ref='Board thickness', kind='thickness'))
    if desired_layers is not None:
        layer_reason = _layer_diff_reason(fusion_layers, desired_layers)
        if layer_reason:
            incoming.append(dict(uuid='board_layers', ref='3D board layers', kind='board_layers', reason=layer_reason))
    if incoming_outline and outgoing_outline and model.edge_signature(board['edges'], outline_tol_mm) != model.edge_signature(fusion_edges, outline_tol_mm):
        conflicts.append(dict(uuid='outline', ref='Board outline', reason='Outline changed in both applications'))
    if outgoing_outline and not fusion_edges:
        unsupported.append(dict(uuid='outline', ref='Board outline', kind='no_outline', reason='No closed Fusion outline selected'))
    status = 'conflict' if conflicts or unsupported else 'both_changed' if incoming and (outgoing or outgoing_outline) else 'kicad_changed' if incoming else 'fusion_changed' if outgoing or outgoing_outline else 'up_to_date'
    summary = [f'Board: {pcb.stem}', f'Status: {status.replace("_", " ")}', f'KiCad changes: {len(incoming)}', f'Fusion placements: {len(outgoing)}', f'Fusion outline changed: {outgoing_outline}']
    summary += [f"KiCad: {i['ref']} ({i.get('reason') or i['kind']})" for i in incoming]
    summary += [f"Fusion: {i['ref']} Δx={i['dx_mm']:.3f}, Δy={i['dy_mm']:.3f} mm, Δrot={i['drot_deg']:.2f}°" for i in outgoing]
    summary += [f"Blocked: {i['ref']}: {i['reason']}" for i in conflicts+unsupported]
    return dict(ok=True, board_name=pcb.stem, pcb_file=str(pcb), pcb_sha256=start_sha, status=status,
                has_changes=bool(incoming or outgoing or outgoing_outline or unsupported), incoming=incoming,
                moved_components=outgoing, moved_components_count=len(outgoing), conflicts=conflicts, unsupported=unsupported,
                outline_changed=outgoing_outline, outline=dict(changed=outgoing_outline,new_primitives=fusion_edges),
                fusion_layers=fusion_layers, summary_text='\n'.join(summary))


def _rebuild_blocked(diff):
    """A rebuild replaces all Fusion geometry, so pending Fusion edits must be sent or undone first.
    A deleted component is the exception: rebuilding is how it comes back."""
    return bool(diff['moved_components'] or diff['outline_changed']
                or any(u.get('kind') != 'missing_occurrence' for u in diff['unsupported']))


def _advance_baseline(pcb, ids, outline=False, all_items=False, thickness=False):
    data = _read_link(pcb); board = _board_state(pcb); state = _fusion_state(pcb); occs = _fusion_map(state)
    if all_items:
        data['kicad'], data['fusion'], data['fusion_edges'] = board, occs, _effective_outline(state)
    else:
        for uid in ids:
            if uid in board['footprints']: data['kicad']['footprints'][uid] = board['footprints'][uid]
            if uid in occs: data['fusion'][uid] = occs[uid]
        if outline:
            data['kicad']['edges'] = board['edges']; data['fusion_edges'] = _effective_outline(state)
        if thickness:
            data['kicad']['thickness_mm'] = board['thickness_mm']
    data['pcb_sha256'] = sha256_file(pcb)
    data['linked_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    _json_write(_link_path(pcb), data)


def _snapshot(pcb, note):
    dest = get_sync_dir_for_pcb(pcb)/'snapshots'; dest.mkdir(exist_ok=True)
    snapshot_id = pcb.stem+'_'+time.strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:8]
    file = dest/(snapshot_id+'.kicad_pcb')
    shutil.copy2(pcb, file)
    entry = dict(snapshot_id=snapshot_id, board_name=pcb.stem, pcb_file=str(pcb), snapshot_file=str(file),
                 pre_push_sha256=sha256_file(file), created_at=time.strftime('%Y-%m-%dT%H:%M:%S%z'), note=note)
    manifest = dest/'manifest.json'
    data = json.loads(manifest.read_text()) if manifest.exists() else []
    data.append(entry); _json_write(manifest, data)
    return entry


def _validate_preservation(before, after, changed_ids, outline, before_root=None, after_root=None, after_fps=None):
    a, b = before_root or parse(before), after_root or parse(after)
    def protected(root):
        return [canonical(n) for n in root.children() if n.kind != 'footprint' and not (outline and n.get('layer') == ['Edge.Cuts'])]
    if protected(a) != protected(b): raise ValueError('Unexpected change outside requested mechanical items')
    before_fps, after_fps = model.parse_footprints(before, a), after_fps or model.parse_footprints(after, b)
    if len(before_fps) != len(after_fps): raise ValueError('Footprint count changed during patch')
    old_nodes, new_nodes = a.children('footprint'), b.children('footprint')
    for i, (old, new) in enumerate(zip(before_fps, after_fps)):
        if old['geometry_sha256'] != new['geometry_sha256']: raise ValueError('Footprint geometry changed during placement patch')
        if (old['uuid'] or old['ref']) not in changed_ids and old != new:
            # Source spans can shift after earlier edits; compare exact AST instead.
            if canonical(old_nodes[i]) != canonical(new_nodes[i]):
                raise ValueError('Unselected footprint changed')


def push_fusion_to_kicad(pcb_file=None, dry_run=False, include_outline=True, include_components=True,
                         pos_tol_mm=.02, rot_tol_deg=.2, outline_tol_mm=.02, refs=None, resolution=None,
                         expected_sha=None, force_snapshot=False, note=''):
    pcb = resolve_pcb_path(pcb_file)
    with _board_lock(pcb):
        diff = diff_fusion_to_kicad(pcb, pos_tol_mm, rot_tol_deg, outline_tol_mm)
        if expected_sha and expected_sha != diff['pcb_sha256']: return dict(ok=False, error='PCB changed since preview; review again')
        selected = [c for c in diff['moved_components'] if include_components and (not refs or c['ref'] in refs)]
        ids = {c['uuid'] for c in selected}; do_outline = include_outline and diff['outline_changed']
        blocked = [c for c in diff['conflicts']+diff['unsupported'] if c['uuid'] in ids or (do_outline and c['uuid']=='outline')]
        if blocked and resolution != 'fusion': return dict(diff, ok=False, error='Resolve selected conflicts before sending changes')
        if any(i['uuid'] in ids and i['kind'] not in ('placement',) for i in diff['incoming']):
            return dict(diff, ok=False, error='Receive geometry/side changes before sending placements for those footprints')
        if any(c['locked'] for c in selected): return dict(diff, ok=False, error='Selected KiCad footprints are locked')
        if any(c['uuid'] in ids for c in diff['unsupported']): return dict(diff, ok=False, error='Unsupported 3D movement must be undone first')
        if dry_run: return dict(diff, dry_run=True, selected_refs=[c['ref'] for c in selected])
        if not selected and not do_outline: return dict(diff, pushed=False, message='No selected Fusion changes to send')
        before = pcb.read_bytes().decode('utf-8'); before_root = parse(before)
        text, missing = model.patch_footprints(before, [dict(uuid=c['uuid'], ref=c['ref'], x=c['new_x_mm'], y=c['new_y_mm'],
                                                             rot=c['new_rotation_deg'], drot=c['drot_deg']) for c in selected], before_root)
        if missing: raise ValueError('Unable to patch '+', '.join(missing))
        if do_outline:
            model.validate_outline(diff['outline']['new_primitives'])
            text = model.replace_edges(text, diff['outline']['new_primitives'])
        after_root = parse(text)
        after_state, after_bbox = _state_from_text(text, after_root)
        after_fps = list(after_state['footprints'].values())
        _validate_preservation(before, text, ids, do_outline, before_root, after_root,
                               after_fps if len(after_fps) == len(after_root.children('footprint')) else None)
        snap = _snapshot(pcb, note or 'Before Fusion placement/outline push')
        _atomic_write(pcb, text, diff['pcb_sha256'])
        with _state_lock:  # the written board was just parsed for validation; don't parse it again
            _remember_state(hashlib.sha256(text.encode('utf-8')).hexdigest(), after_state, after_bbox)
        _advance_baseline(pcb, ids, do_outline)
        return dict(diff, pushed=True, snapshot_file=snap['snapshot_file'], components_updated_count=len(selected), outline_updated=do_outline,
                    message='Saved PCB updated. Reload it in KiCad before editing further; run DRC and repair routing as needed.')


def rollback_kicad_pcb(pcb_file=None, snapshot_id=None, list_only=False):
    pcb = resolve_pcb_path(pcb_file)
    manifest = get_sync_dir_for_pcb(pcb)/'snapshots/manifest.json'
    entries = [s for s in json.loads(manifest.read_text()) if s['board_name']==pcb.stem] if manifest.exists() else []
    for s in entries:
        # Recorded as absolute paths; after the project folder moves, the file is still beside the manifest.
        if not Path(s['snapshot_file']).is_file():
            s['snapshot_file'] = str(manifest.parent/Path(s['snapshot_file']).name)
    if list_only: return dict(ok=True, snapshots=list(reversed(entries)))
    entries = [s for s in entries if snapshot_id is None or snapshot_id == s['snapshot_id']
               or Path(str(snapshot_id)).name == Path(s['snapshot_file']).name]
    if not entries: return dict(ok=False, error='Snapshot not found')
    target = entries[-1]
    with _board_lock(pcb):
        current_sha = sha256_file(pcb)
        raw = Path(target['snapshot_file']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != target['pre_push_sha256']: raise ValueError('Snapshot checksum mismatch')
        content = raw.decode('utf-8')
        parse(content)
        recovery = _snapshot(pcb, 'Recovery copy before rollback')
        _atomic_write(pcb, content, current_sha)
    return dict(ok=True, restored_from_file=target['snapshot_file'], recovery_snapshot=recovery['snapshot_file'],
                message='PCB restored. Reload in KiCad; Fusion remains unchanged and incoming changes will be shown.')


def export_kicad_pcb(pcb_file, force=False, include_silkscreen=False, include_pads=False,
                     include_soldermask=False, include_tracks=False, include_zones=False):
    pcb = resolve_pcb_path(pcb_file); sync = get_sync_dir_for_pcb(pcb)
    sha = sha256_file(pcb); iface = extract_pcb_mechanical_interface(pcb)
    step, dxf = sync/(pcb.stem+'.step'), sync/(pcb.stem+'_EdgeCuts.dxf')
    cache = sync/(pcb.stem+'-export.json')
    old = json.loads(cache.read_text()) if cache.exists() else {}
    export_opts = dict(include_silkscreen=bool(include_silkscreen), include_pads=bool(include_pads),
                       include_soldermask=bool(include_soldermask), include_tracks=bool(include_tracks),
                       include_zones=bool(include_zones))
    old_opts = old.get('export_opts', dict(include_silkscreen=False, include_pads=False,
                                           include_soldermask=False, include_tracks=False, include_zones=False))
    if force or old.get('pcb_sha256') != sha or old_opts != export_opts or not dxf.exists() or (iface['edge_primitives'] and not step.exists()):
        cli = find_kicad_cli()
        # Export into temporary paths: a failed export never leaves a stale STEP presented as current.
        with tempfile.TemporaryDirectory(dir=sync) as td:
            tmpstep, tmpdxf = Path(td)/(pcb.stem+'.step'), Path(td)/(pcb.stem+'.dxf')
            jobs = [('dxf', ['--mode-single','--ou','mm','--layers','Edge.Cuts','--output',str(tmpdxf)], tmpdxf, dxf)]
            if iface['edge_primitives']:
                step_args = ['--subst-models','--force','--user-origin','0x0mm']
                if include_silkscreen: step_args.append('--include-silkscreen')
                if include_pads: step_args.append('--include-pads')
                if include_soldermask: step_args.append('--include-soldermask')
                if include_tracks: step_args.append('--include-tracks')
                if include_zones: step_args.append('--include-zones')
                step_args.extend(['--output',str(tmpstep)])
                jobs.append(('step', step_args, tmpstep, step))
            missing_models = []
            for kind, args, src, dest in jobs:
                proc = subprocess.run([cli,'pcb','export',kind]+args+[str(pcb)],capture_output=True,text=True,timeout=240)
                if kind == 'step':
                    missing_models = sorted(set(re.findall(r'Could not add 3D model for (\S+?)\.?\s*$',
                                                           (proc.stdout or '')+'\n'+(proc.stderr or ''), re.M)))
                ok_rc = (proc.returncode == 0) or (kind == 'step' and proc.returncode == 2 and src.is_file() and src.stat().st_size > 0)
                if not ok_rc or not src.is_file():
                    raise RuntimeError(f'KiCad {kind} export failed: {proc.stderr or proc.stdout}')
            if sha256_file(pcb) != sha: raise RuntimeError('PCB changed during export; try again')
            for _, _, src, dest in jobs: os.replace(src, dest)
        cache_payload = dict(pcb_sha256=sha)
        if any(export_opts.values()): cache_payload['export_opts'] = export_opts
        if missing_models: cache_payload['missing_models'] = missing_models
        _json_write(cache, cache_payload)
    else:
        missing_models = old.get('missing_models', [])
    iface_path = sync/(pcb.stem+'-interface.json'); _json_write(iface_path, iface)
    return dict(ok=True, board_name=pcb.stem, pcb_file=str(pcb), pcb_sha256=sha,
                step_file=str(step) if iface['edge_primitives'] else None, interface_file=str(iface_path),
                interface_json=str(iface_path), interface=iface, export_opts=export_opts,
                **_missing_model_report(missing_models))


def _missing_model_report(missing):
    if not missing:
        return {}
    return dict(missing_models=missing,
                warning=(f"KiCad found no 3D model for {', '.join(missing)}, so these come in without a body and "
                         "can't be linked or moved. Check each footprint's 3D model path in KiCad (boards from "
                         "older KiCad versions often point at ${KICADn_3DMODEL_DIR}/...wrl files that KiCad 10 "
                         "no longer ships; use the .step file instead)."))


def import_and_link_kicad_pcb(pcb_file, position_mm=None, create_sketch=True, force_export=False, no_open=False,
                              include_silkscreen=False, include_pads=False, include_soldermask=False,
                              include_tracks=False, include_zones=False):
    pcb = resolve_pcb_path(pcb_file)
    with _board_lock(pcb):
        exp = export_kicad_pcb(pcb, force_export, include_silkscreen=include_silkscreen, include_pads=include_pads,
                               include_soldermask=include_soldermask, include_tracks=include_tracks,
                               include_zones=include_zones)
        if no_open: return exp
        res = call_fusion_bridge('import_board', dict(exp, position_mm=position_mm or [0,0,0], create_sketch=create_sketch), timeout=120)
        if not res.get('ok'): return res
        linked = link_fusion_pcb(pcb)
        return dict(exp, **{k:v for k,v in linked.items() if k!='pcb_file'}, imported=True)


def export_board_substrate(pcb_file, include_silkscreen=False, include_pads=False,
                           include_soldermask=False, include_tracks=False, include_zones=False):
    """Export only the PCB solid (and optional 3D board surface layers); never export components."""
    pcb = resolve_pcb_path(pcb_file)
    sha = sha256_file(pcb)
    interface = extract_pcb_mechanical_interface(pcb)
    if not interface['edge_primitives']:
        raise ValueError('KiCad has no closed board outline to receive')
    model.validate_outline(interface['edge_primitives'])
    export_opts = _normalize_layer_opts(include_silkscreen=include_silkscreen, include_pads=include_pads,
                                        include_soldermask=include_soldermask)
    sync = get_sync_dir_for_pcb(pcb)
    with tempfile.TemporaryDirectory(dir=sync) as directory:
        staged = Path(directory)/(pcb.stem+'-substrate.step')
        cmd = [find_kicad_cli(), 'pcb', 'export', 'step', '--board-only', '--force', '--user-origin', '0x0mm']
        if include_silkscreen: cmd.append('--include-silkscreen')
        if include_pads: cmd.append('--include-pads')
        if include_soldermask: cmd.append('--include-soldermask')
        if include_tracks: cmd.append('--include-tracks')
        if include_zones: cmd.append('--include-zones')
        cmd.extend(['--output', str(staged), str(pcb)])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        ok_rc = (proc.returncode == 0) or (proc.returncode == 2 and staged.is_file() and staged.stat().st_size > 0)
        if not ok_rc or not staged.is_file():
            raise RuntimeError('KiCad board-solid export failed: '+(proc.stderr or proc.stdout))
        if sha256_file(pcb) != sha:
            raise RuntimeError('PCB changed during outline export; review again')
        # Unique names prevent a concurrent export from replacing a reviewed payload.
        destination = sync/(pcb.stem+'-substrate-'+uuid.uuid4().hex[:12]+'.step')
        os.replace(staged, destination)
    return dict(ok=True, board_name=pcb.stem, pcb_file=str(pcb), pcb_sha256=sha,
                board_step_file=str(destination), interface=interface, export_opts=export_opts)


def update_from_kicad(pcb_file=None, dry_run=False, refs=None, resolution=None, replace_geometry=False,
                      expected_sha=None, prepared_outline=None, include_silkscreen=None,
                      include_pads=None, include_soldermask=None, include_tracks=False, include_zones=False):
    pcb = resolve_pcb_path(pcb_file)
    with _board_lock(pcb):
        explicit_layers = any(v is not None for v in (include_silkscreen, include_pads, include_soldermask))
        desired_layers = (_normalize_layer_opts(prepared_outline.get('export_opts')) if (prepared_outline and prepared_outline.get('export_opts') is not None)
                          else (_normalize_layer_opts(include_silkscreen=include_silkscreen, include_pads=include_pads, include_soldermask=include_soldermask) if explicit_layers else None))
        diff = diff_fusion_to_kicad(pcb, desired_layers=desired_layers)
        if expected_sha and expected_sha != diff['pcb_sha256']: return dict(ok=False, error='PCB changed since preview; review again')
        selected = [i for i in diff['incoming'] if not refs or i['ref'] in refs]
        ids = {i['uuid'] for i in selected}
        if diff['conflicts'] and any(i['uuid'] in ids for i in diff['conflicts']) and resolution != 'kicad':
            return dict(diff, ok=False, error='Resolve selected conflicts before receiving changes')
        substrate = [i for i in selected if i['kind'] in ('outline', 'thickness', 'board_layers')]
        structural = any(i['kind'] not in ('placement', 'outline', 'thickness', 'board_layers') for i in selected)
        if dry_run:
            return dict(diff, dry_run=True, requires_geometry_rebuild=structural,
                        requires_outline_update=bool(substrate))
        if not selected and not replace_geometry: return dict(diff, updated=False)
        structural = structural or replace_geometry
        if structural:
            if not replace_geometry: return dict(diff, ok=False, error='Model and added/deleted footprint changes require an explicit geometry rebuild (--replace-geometry)')
            if refs: return dict(diff, ok=False, error='Geometry rebuild receives the whole board; remove component selection')
            if _rebuild_blocked(diff):
                return dict(diff, ok=False, error='Send or undo Fusion changes before rebuilding geometry')
            layer_base = desired_layers if desired_layers is not None else diff.get('fusion_layers', {})
            extra_opts = dict(include_silkscreen=bool(layer_base.get('include_silkscreen')),
                              include_pads=bool(layer_base.get('include_pads')),
                              include_soldermask=bool(layer_base.get('include_soldermask')),
                              include_tracks=bool(include_tracks), include_zones=bool(include_zones))
            exp = export_kicad_pcb(pcb, force=True, **extra_opts) if any(extra_opts.values()) else export_kicad_pcb(pcb, force=True)
            if not exp['step_file']: return dict(ok=False,error='Cannot rebuild an empty board without an outline')
            res = call_fusion_bridge('replace_board_geometry', exp, timeout=120)
            if not res.get('ok'): return res
            linked = link_fusion_pcb(pcb)
            return dict(linked, updated=True, rebuilt=True, message='Previous geometry retained hidden. Reattach external joints/projections to the new geometry as needed.')
        baseline = _read_link(pcb)
        changes, accepted_without_body = [], []
        for i in selected:
            if i['kind'] in ('outline', 'thickness', 'board_layers'):
                continue
            uid, fp = i['uuid'], i['new']
            if i.get('no_3d_body'):
                accepted_without_body.append(i['ref']); continue
            ob = baseline['fusion'].get(uid)
            if not ob: return dict(diff, ok=False, error=i['ref']+' has no linked 3D occurrence; use geometry rebuild')
            r_delta = model.angle(fp['rotation_deg']-i['old']['rotation_deg'])
            changes.append(dict(uuid=uid, ref=fp['ref'], kx_mm=fp['expected_kx_mm'], ky_mm=fp['expected_ky_mm'], yaw_deg=ob['yaw_deg']+r_delta))
        if sha256_file(pcb) != diff['pcb_sha256']: return dict(ok=False, error='PCB changed before applying update; review again')
        if substrate:
            if any(i['kind'] in ('outline', 'thickness') and i['uuid'] not in ids for i in diff['incoming']):
                return dict(diff, ok=False, error='Receive the board outline and thickness together')
            if diff['outline_changed'] and resolution != 'kicad':
                return dict(diff, ok=False, error='Fusion outline also changed; explicitly choose Keep KiCad to receive the board solid')
            layer_opts = desired_layers if desired_layers is not None else diff.get('fusion_layers', {})
            exported = prepared_outline or (export_board_substrate(pcb, **layer_opts) if any(layer_opts.values()) else export_board_substrate(pcb))
            if exported['pcb_sha256'] != diff['pcb_sha256']:
                return dict(ok=False, error='PCB changed since the board-solid export; review again')
            res = call_fusion_bridge('update_board_outline', exported, timeout=120)
            if not res.get('ok'): return res
            if sha256_file(pcb) != diff['pcb_sha256']:
                return dict(ok=False, error='PCB changed while Fusion received the outline; review again')
            _advance_baseline(pcb, set(), outline=True, thickness=True)
        if changes:
            res = call_fusion_bridge('apply_placements', dict(board_name=pcb.stem, pcb_file=str(pcb), changes=changes))
            if not res.get('ok'): return res
        if sha256_file(pcb) != diff['pcb_sha256']: return dict(ok=False,error='PCB changed while Fusion was updating; baseline retained. Review again.')
        _advance_baseline(pcb, ids-{'outline', 'thickness', 'board_layers'})
        return dict(ok=True, updated=True, outline_updated=bool(substrate),
                    components_updated_count=len(changes), accepted_without_3d_body=accepted_without_body, pcb_file=str(pcb))
