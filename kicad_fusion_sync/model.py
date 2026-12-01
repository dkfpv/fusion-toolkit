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


def parse_edges(text):
    root = parse(text)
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


def patch_footprint(text, fp_uuid, ref, new_x, new_y, new_rot, drot_deg):
    root = parse(text)
    target = None
    for n in root.children('footprint'):
        props = {p.atoms()[1]: p.atoms()[2] for p in n.children('property')}
        if (fp_uuid and n.get('uuid') == [fp_uuid]) or (not fp_uuid and props.get('Reference') == ref):
            target = n; break
    if target is None or target.child('at') is None:
        return text, False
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
    return patch(text, edits), True


def parse_footprints(text):
    fps = []
    for n in parse(text).children('footprint'):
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
        block = text[n.start:n.end]
        # Normalize board-frame placement before fingerprinting geometry/properties.
        standalone = '(kicad_pcb ' + block + ')'
        normalized, _ = patch_footprint(standalone, uid, ref, 0, 0, 0, -rot if rot else 360)
        fingerprint = hashlib.sha256(json.dumps(canonical(parse(normalized)), sort_keys=True).encode()).hexdigest()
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
    spans = parse_edges(text)['block_spans']
    edits = [(s, e, '') for s, e in spans]
    edits.append((root.end-1, root.end-1, ''.join(blocks)+'\n'))
    return patch(text, edits)


def validate_outline(primitives):
    """Reject open/branched loops and degenerate edges; KiCad DRC remains authoritative."""
    degrees = {}
    for p in normalize_edges(primitives):
        if p['type'] == 'gr_circle':
            if p['radius_mm'] <= 0: raise ValueError('Invalid circle radius')
            continue
        a, b = p['start_mm'], p['end_mm']
        if math.dist(a, b) < .001: raise ValueError('Zero-length outline edge')
        for pt in (a, b):
            key = tuple(round(float(v), 3) for v in pt)
            degrees[key] = degrees.get(key, 0)+1
    if any(v != 2 for v in degrees.values()):
        raise ValueError('Outline contains open or branched loops; close the sketch before pushing')
