"""KiCad mechanical data and source-preserving placement/outline editing."""
import hashlib
import json
import math
from pathlib import Path
from .sexpr import parse, patch, canonical, Node, quote


def angle(v):
    return round((v + 180) % 360 - 180, 6)


def fmt(v):
    if not math.isfinite(float(v)):
        raise ValueError("Coordinates must be finite")
    return ('%.6f' % float(v)).rstrip('0').rstrip('.') or '0'


def _point(node, key):
    return list(map(float, node.get(key, [])[:2]))


def normalize_edges(primitives):
    out = []
    for p in primitives:
        t = p['type'].removeprefix('gr_')
        if t in ('rect', 'poly'):
            pts = p['points_mm']
            if t == 'rect':
                (x, y), (u, v) = pts
                pts = [[x, y], [u, y], [u, v], [x, v]]
            out.extend(dict(type='gr_line', start_mm=a, end_mm=b, points_mm=[a, b])
                       for a, b in zip(pts, pts[1:] + pts[:1]))
        elif t in ('line', 'arc', 'circle'):
            q = dict(p, type='gr_' + t)
            if t == 'line':
                q['points_mm'] = [p['start_mm'], p['end_mm']]
            elif t == 'arc':
                q['points_mm'] = [p['start_mm'], p['mid_mm'], p['end_mm']]
            out.append(q)
        else:
            raise ValueError('Unsupported outline primitive: ' + t)
    return out


def edge_signature(primitives, tolerance=.005):
    def pt(p):
        return tuple(round(float(x) / tolerance) for x in p)
    sig = []
    for p in normalize_edges(primitives):
        if p['type'] == 'gr_circle':
            sig.append(('circle', pt(p['center_mm']), round(p['radius_mm'] / tolerance)))
        elif p['type'] == 'gr_arc':
            ends = sorted([pt(p['start_mm']), pt(p['end_mm'])])
            sig.append(('arc', ends[0], pt(p['mid_mm']), ends[1]))
        else:
            ends = sorted([pt(p['start_mm']), pt(p['end_mm'])])
            sig.append(('line', ends[0], ends[1]))
    return sorted(sig)


def parse_edges(text, root=None):
    root = root or parse(text)
    prims, spans, xs, ys = [], [], [], []
    for n in root.children():
        if not n.kind.startswith('gr_') or n.get('layer') != ['Edge.Cuts']:
            continue
        p = {'type': n.kind, 'uuid': (n.get('uuid') or [''])[0]}
        if n.kind in ('gr_line', 'gr_rect'):
            p['start_mm'], p['end_mm'] = _point(n, 'start'), _point(n, 'end')
            pts = [p['start_mm'], p['end_mm']]
        elif n.kind == 'gr_arc':
            p['start_mm'], p['mid_mm'], p['end_mm'] = (_point(n, k) for k in ('start', 'mid', 'end'))
            pts = [p['start_mm'], p['mid_mm'], p['end_mm']]
        elif n.kind == 'gr_circle':
            p['center_mm'] = _point(n, 'center')
            e = _point(n, 'end')
            p['radius_mm'] = math.dist(p['center_mm'], e)
            x, y = p['center_mm']; r = p['radius_mm']
            pts = [[x-r, y-r], [x+r, y+r]]
        elif n.kind == 'gr_poly':
            pts = [list(map(float, v.atoms()[1:3])) for v in n.child('pts').children('xy')]
        else:
            raise ValueError('Unsupported Edge.Cuts item: ' + n.kind)
        p['points_mm'] = pts
        prims.append(p); spans.append((n.start, n.end))
        xs.extend(p[0] for p in pts); ys.extend(p[1] for p in pts)
    bbox = None
    if xs:
        bbox = dict(min_xy_mm=[min(xs), min(ys)], max_xy_mm=[max(xs), max(ys)],
                    width_mm=max(xs)-min(xs), height_mm=max(ys)-min(ys))
    return dict(edge_primitives=normalize_edges(prims), block_spans=spans, outline_bbox_mm=bbox)


def _footprint_edits(target, new_x, new_y, new_rot, drot_deg):
    at = target.child('at')
    edits = [(at.start, at.end, '(at %s %s %s)' % (fmt(new_x), fmt(new_y), fmt(angle(new_rot))))]
    # Child coordinates are local. Only pad/text angles are in the board frame.
    if abs(drot_deg) > 1e-8:
        for child in target.children():
            if child.kind not in ('pad', 'property', 'fp_text'):
                continue
            at = child.child('at')
            if at:
                vals = list(map(float, at.atoms()[1:]))
                old_angle = vals[2] if len(vals) > 2 else 0
                edits.append((at.start, at.end, '(at %s %s %s)' % (fmt(vals[0]), fmt(vals[1]), fmt(angle(old_angle+drot_deg)))))
    return edits


def patch_footprints(text, changes, root=None):
    """Move several footprints with one parse. Each change is a dict with uuid, ref, x, y, rot, drot.
    Returns the new text and the references that could not be found."""
    root = root or parse(text)
    by_uuid, by_ref = {}, {}
    for n in root.children('footprint'):
        uid = n.get('uuid')
        if uid:
            by_uuid.setdefault(uid[0], n)
        for p in n.children('property'):
            atoms = p.atoms()
            if len(atoms) > 2 and atoms[1] == 'Reference':
                by_ref.setdefault(atoms[2], n)
                break
    edits, missing = [], []
    for c in changes:
        target = by_uuid.get(c['uuid']) if c.get('uuid') else by_ref.get(c['ref'])
        if target is None or target.child('at') is None:
            missing.append(c['ref'])
            continue
        edits.extend(_footprint_edits(target, c['x'], c['y'], c['rot'], c['drot']))
    return patch(text, edits), missing


def patch_footprint(text, fp_uuid, ref, new_x, new_y, new_rot, drot_deg):
    text, missing = patch_footprints(text, [dict(uuid=fp_uuid, ref=ref, x=new_x, y=new_y, rot=new_rot, drot=drot_deg)])
    return text, not missing


def _fingerprint(n, rot):
    """Hash of everything in a footprint except where it sits: its own position is zeroed and the
    board-frame pad/text angles are turned back by the footprint rotation."""
    drot = -rot if rot else 360
    turn = abs(drot) > 1e-8
    values, own_at = [], n.child('at')
    placed = own_at is not None
    for v in n.values:
        if not isinstance(v, Node):
            values.append(v)
        elif v is own_at:
            values.append(['at', '0', '0', '0'])
        elif placed and turn and v.kind in ('pad', 'property', 'fp_text') and v.child('at'):
            at = v.child('at')
            vals = list(map(float, at.atoms()[1:]))
            new_at = ['at', fmt(vals[0]), fmt(vals[1]), fmt(angle((vals[2] if len(vals) > 2 else 0)+drot))]
            values.append([new_at if c is at else canonical(c) if isinstance(c, Node) else c for c in v.values])
        else:
            values.append(canonical(v))
    return hashlib.sha256(json.dumps(['kicad_pcb', values], sort_keys=True).encode()).hexdigest()


def parse_footprints(text, root=None):
    fps = []
    for n in (root or parse(text)).children('footprint'):
        props = {p.atoms()[1]: p.atoms()[2] for p in n.children('property')}
        at = list(map(float, n.get('at', [0, 0, 0])))
        x, y = at[:2]; rot = at[2] if len(at) > 2 else 0
        layer = n.get('layer', ['F.Cu'])[0]
        ref = props.get('Reference', '')
        uid = n.get('uuid', [''])[0]
        models = n.children('model')
        off, mrot = [0., 0., 0.], [0., 0., 0.]
        if models:
            for key, dest in [('offset', off), ('rotate', mrot)]:
                part = models[0].child(key)
                if part:
                    dest[:] = list(map(float, part.get('xyz', [0, 0, 0])))
        model_names = [m.atoms()[1] for m in models]
        pads = n.children('pad')
        drills = [float(p.get('drill')[0]) for p in pads if p.get('drill') and p.get('drill')[0] != 'oval']
        name = n.atoms()[1]
        mh = 'mountinghole' in name.lower() or ref.upper().startswith(('MH', 'MTG')) or (ref.startswith('H') and bool(drills))
        role = 'mounting_hole' if mh else ('connector' if ref.startswith(('J', 'P')) else 'component')
        r = math.radians(rot); s = -1 if layer.startswith('B.') else 1
        fingerprint = _fingerprint(n, rot)
        fps.append(dict(ref=ref, uuid=uid, footprint=name, value=props.get('Value', ''),
                        layer=layer, side='bottom' if s < 0 else 'top', x_mm=x, y_mm=y, rotation_deg=rot,
                        model_offset_xyz_mm=off, model_rotate_xyz_deg=mrot,
                        expected_kx_mm=x+off[0]*math.cos(r)-s*off[1]*math.sin(r),
                        expected_ky_mm=y-off[0]*math.sin(r)-s*off[1]*math.cos(r),
                        models_3d=model_names, model_stems=[Path(m).stem for m in model_names],
                        is_mounting_hole=mh, drill_mm=max(drills) if drills else None, role=role,
                        locked=('locked' in n.atoms() or n.get('locked') == ['yes']),
                        geometry_sha256=fingerprint, span=(n.start, n.end)))
    return fps


def replace_edges(text, primitives):
    import uuid
    primitives = normalize_edges(primitives)
    if not primitives:
        raise ValueError('Refusing to erase the entire board outline')
    blocks = []
    for p in primitives:
        t = p['type']
        if t == 'gr_circle':
            c = p['center_mm']; r = p['radius_mm']
            coords = [('center', c), ('end', [c[0]+r, c[1]])]
        else:
            coords = [('start', p['start_mm'])]
            if t == 'gr_arc': coords.append(('mid', p['mid_mm']))
            coords.append(('end', p['end_mm']))
        content = ' '.join('(%s %s %s)' % (k, fmt(v[0]), fmt(v[1])) for k, v in coords)
        blocks.append('\n\t(%s %s (stroke (width 0.1) (type default)) (layer "Edge.Cuts") (uuid %s))' % (t, content, quote(p.get('uuid') or uuid.uuid4())))
    root = parse(text)
    spans = parse_edges(text, root)['block_spans']
    edits = [(s, e, '') for s, e in spans]
    edits.append((root.end-1, root.end-1, ''.join(blocks)+'\n'))
    return patch(text, edits)


def validate_outline(primitives, tolerance=.01):
    """Reject open/branched loops and degenerate edges; KiCad DRC remains authoritative.
    Ends closer than the tolerance count as joined: real boards carry micron-sized gaps that KiCad accepts."""
    points, counts, grid = [], [], {}
    def join(pt):
        x, y = float(pt[0]), float(pt[1])
        cx, cy = math.floor(x/tolerance), math.floor(y/tolerance)
        for i in (j for dx in (-1, 0, 1) for dy in (-1, 0, 1) for j in grid.get((cx+dx, cy+dy), ())):
            if math.dist((x, y), points[i]) <= tolerance:
                counts[i] += 1
                return
        grid.setdefault((cx, cy), []).append(len(points))
        points.append((x, y)); counts.append(1)
    for p in normalize_edges(primitives):
        if p['type'] == 'gr_circle':
            if p['radius_mm'] <= 0: raise ValueError('Invalid circle radius')
            continue
        a, b = p['start_mm'], p['end_mm']
        if math.dist(a, b) < .001: raise ValueError('Zero-length outline edge')
        if math.dist(a, b) <= tolerance: continue  # a sliver bridging a gap; its neighbours meet within tolerance
        join(a); join(b)
    loose = [pt for pt, n in zip(points, counts) if n != 2]
    if loose:
        raise ValueError('Outline is not closed: %d loose or branching end(s), the first near X %s, Y %s mm'
                         % (len(loose), fmt(round(loose[0][0], 3)), fmt(round(loose[0][1], 3))))
