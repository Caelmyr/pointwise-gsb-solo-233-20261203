"""Physical shell topology, printable guides and interoperable textured mesh files."""
from collections import defaultdict
from io import BytesIO
import json
import math
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
from xml.sax.saxutils import escape

import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import binary_dilation, label

from .paper import fold_model, read_faces, matching_hinges, signed_area, source_arrays
from .shell_tools import boundary_edges
from .values import InputError, integer, sequence, value_range


def edge_assignment(model, tolerance):
    edges = boundary_edges(model)
    matches = defaultdict(list)
    for i, first in enumerate(edges):
        for j, second in enumerate(edges[i+1:], i+1):
            if first['face'] == second['face']:
                continue
            delta = np.linalg.norm(first['points']-second['points'][::-1], axis=1)
            same = np.linalg.norm(first['points']-second['points'], axis=1)
            error = float(min(delta.max(), same.max()))
            if error <= tolerance:
                matches[i].append((j, error, bool(delta.max() <= same.max())))
                matches[j].append((i, error, bool(delta.max() <= same.max())))
    pairs = []
    unmatched = []
    ambiguous = []
    for index, edge in enumerate(edges):
        choices = matches[index]
        if not choices:
            unmatched.append(edge['id'])
        elif len(choices) > 1:
            ambiguous.append({'edge': edge['id'], 'candidates': [edges[j]['id'] for j, _, _ in choices]})
        elif index < choices[0][0]:
            other, error, reversed_ends = choices[0]
            if len(matches[other]) != 1:
                continue
            pairs.append({'first': edge['id'], 'second': edges[other]['id'],
                          'gap_mm': error, 'opposite_boundary_directions': reversed_ends})
    return edges, pairs, unmatched, ambiguous


def unique_vertices(vertices, tolerance):
    groups = []
    assignments = []
    for points in vertices:
        face = []
        for point in points:
            match = next((i for i, group in enumerate(groups) if np.linalg.norm(group-point) <= tolerance), None)
            if match is None:
                match = len(groups)
                groups.append(point)
            face.append(match)
        assignments.append(face)
    return groups, assignments


def physical_topology(frame, options):
    model = fold_model(frame, options)
    tolerance = value_range(options.get('seam_tolerance_mm', .05), 'Shell vertex tolerance', .0001, 10)
    edges, pairs, unmatched, ambiguous = edge_assignment(model, tolerance)
    vertices, incidence = unique_vertices(model['vertices'], tolerance)
    edge_faces = defaultdict(list)
    for face, indices in enumerate(incidence):
        for a, b in zip(indices, indices[1:]+indices[:1]):
            edge_faces[tuple(sorted((a, b)))].append(face)
    nonmanifold = [{'vertex_pair': list(key), 'faces': [model['faces'][i].name for i in faces]}
                   for key, faces in edge_faces.items() if len(faces) > 2]
    signed_volume = 0.
    area = 0.
    for points in model['vertices']:
        for t in range(1, len(points)-1):
            a, b, c = points[[0, t, t+1]]
            signed_volume += float(np.dot(a, np.cross(b, c)))/6
            area += float(np.linalg.norm(np.cross(b-a, c-a)))/2
    closed = not unmatched and not ambiguous and not nonmanifold
    euler = len(vertices)-len(edge_faces)+len(model['faces'])
    report = {'title': 'Folded shell boundary topology', 'seam_pairs': pairs,
              'unmatched_edges': unmatched, 'ambiguous_edges': ambiguous,
              'nonmanifold_edges': nonmanifold, 'face_vertex_indices': incidence,
              'statistics': {'vertices': len(vertices), 'edges': len(edge_faces),
                             'faces': len(model['faces']), 'euler_characteristic': euler,
                             'surface_area_mm2': area, 'closed_by_endpoint_fit': closed,
                             'oriented_volume_mm3': signed_volume if closed else None},
              'scope': 'Endpoint welding within the declared tolerance. Closed topology does not imply no self-intersection.'}
    return report, source_arrays(frame, model['faces'])


def crease_ink(frame, options):
    faces = read_faces(frame, options)
    hinges = matching_hinges(faces)
    dark = value_range(options.get('crease_dark_max', 100), 'Maximum crease gray code', 0, 254)
    half_width = integer(options.get('crease_half_width_px', 2), 'Crease inspection half-width', 0, 10)
    profile = []
    shown = np.zeros(frame.shape, dtype=bool)
    gaps = np.zeros(frame.shape, dtype=bool)
    rawgray = frame.rgb.astype(float).mean(axis=2)
    for hinge in hinges:
        a, b = hinge['a'], hinge['b']
        distance = float(np.linalg.norm(b-a))
        tangent = (b-a)/distance
        normal = np.array([-tangent[1], tangent[0]])
        stations = []
        for t in np.linspace(0, 1, max(2, int(math.ceil(distance))+1)):
            centre = a+t*(b-a)
            samples = np.rint(centre+np.arange(-half_width, half_width+1)[:, None]*normal).astype(int)
            within = ((samples[:, 0] >= 0) & (samples[:, 0] < frame.shape[1]) &
                      (samples[:, 1] >= 0) & (samples[:, 1] < frame.shape[0]))
            samples = samples[within]
            supported = frame.valid[samples[:, 1], samples[:, 0]]
            measured = samples[supported]
            cx, cy = np.rint(centre).astype(int)
            shown[cy, cx] = bool(len(measured))
            if not len(measured):
                state, code = 'unmeasured', None
            else:
                code = float(rawgray[measured[:, 1], measured[:, 0]].min())
                state = 'observed_dark_line' if code <= dark else 'measured_line_gap'
                gaps[cy, cx] = state == 'measured_line_gap'
            stations.append({'x': int(cx), 'y': int(cy), 'station_mm': t*distance*frame.metadata.mm_per_pixel,
                             'state': state, 'minimum_measured_gray': code})
        profile.append({'hinge': hinge['id'], 'stations': stations,
                        'unmeasured_stations': sum(row['state'] == 'unmeasured' for row in stations),
                        'measured_gaps': sum(row['state'] == 'measured_line_gap' for row in stations)})
    arrays = source_arrays(frame, faces)
    arrays['path'] = shown
    arrays['gaps'] = gaps
    return {'title': 'Original crease-line support', 'profiles': profile,
            'statistics': {'hinges': len(profile), 'observed_gap_stations': int(gaps.sum())},
            'scope': 'Observed dark ink near a user-marked crease, not evidence that paper was physically scored.'}, arrays


def face_print_regions(frame, options):
    faces = read_faces(frame, options)
    threshold = value_range(options.get('print_dark_max', 110), 'Printed mark gray threshold', 0, 254)
    rgb = frame.rgb.astype(float)
    dark = np.mean(rgb, axis=2) <= threshold
    margin = value_range(options.get('print_edge_margin_mm', 1), 'Printed mark edge margin', 0, 50)
    rows = []
    union = np.zeros(frame.shape, dtype=bool)
    edge_risk = np.zeros(frame.shape, dtype=bool)
    yy, xx = np.indices(frame.shape)
    sites = np.stack([xx, yy], axis=-1)
    for face in faces:
        # Ignore the one-pixel drawing outline when measuring interior print.
        face_inside = face.mask.copy()
        minimum = np.full(frame.shape, np.inf)
        for a, b in face.edges:
            delta = b-a
            t = np.clip(((sites-a)*delta).sum(axis=-1)/float(np.dot(delta, delta)), 0, 1)
            nearest = a+t[:, :, None]*delta
            minimum = np.minimum(minimum, np.linalg.norm(sites-nearest, axis=-1))
        measured = face_inside & frame.valid & (minimum > 2)
        marks = dark & measured
        near = marks & (minimum*frame.metadata.mm_per_pixel < margin)
        blobs, count = label(marks)
        pieces = []
        for component in range(1, count+1):
            selected = blobs == component
            py, px = np.nonzero(selected)
            if len(px) < 2:
                continue
            pieces.append({'measured_pixels': int(len(px)), 'original_bounds': [int(px.min()), int(py.min()), int(px.max()), int(py.max())],
                           'minimum_edge_margin_mm': float(minimum[selected].min()*frame.metadata.mm_per_pixel)})
        rows.append({'face': face.name, 'printed_components': pieces, 'measured_mark_pixels': int(marks.sum()),
                     'near_edge_mark_pixels': int(near.sum()), 'supported_face_pixels': int(measured.sum())})
        union |= marks
        edge_risk |= near
    arrays = source_arrays(frame, faces)
    arrays['selection'] = union
    arrays['uncertain'] = edge_risk
    return {'title': 'Original face print and crease clearance', 'faces': rows,
            'statistics': {'faces': len(rows), 'near_edge_print_pixels': int(edge_risk.sum())},
            'scope': 'Original thresholded print pixels. No inference across missing camera support.'}, arrays


def source_position(frame, options):
    model = fold_model(frame, options)
    x = value_range(options.get('paper_x', 205), 'Original paper x', 0, frame.shape[1]-1)
    y = value_range(options.get('paper_y', 200), 'Original paper y', 0, frame.shape[0]-1)
    site = np.array([x, y])
    rows = []
    from .paper import transformed
    for i, face in enumerate(model['faces']):
        if not face.mask[int(round(y)), int(round(x))]:
            continue
        xyz = transformed(site[None, :]*model['scale'], model['matrices'][i])[0]
        rows.append({'face': face.name, 'position_mm': xyz.tolist(),
                     'front_normal': model['normals'][i].tolist()})
    supported = bool(frame.valid[int(round(y)), int(round(x))])
    return {'title': 'Original mark in folded space', 'original_site': [x, y],
            'original_supported': supported,
            'original_rgb': frame.rgb[int(round(y)), int(round(x))].tolist() if supported else None,
            'folded_positions': rows,
            'state': 'on_marked_paper' if rows else 'outside_marked_faces'}, source_arrays(frame, model['faces'])


def net_svg(frame, options):
    model = fold_model(frame, options)
    scale = model['scale']
    width, height = frame.shape[1]*scale, frame.shape[0]*scale
    lines = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.8g}mm" height="{height:.8g}mm" viewBox="0 0 {width:.8g} {height:.8g}">',
             '<rect width="100%" height="100%" fill="white"/>',
             '<g fill="none" stroke="#111" stroke-width="0.2">']
    for edge in boundary_edges(model):
        a, b = edge['original_points']*scale
        lines.append(f'<path d="M{a[0]:.8g},{a[1]:.8g}L{b[0]:.8g},{b[1]:.8g}"/>')
    lines.append('</g><g fill="none" stroke="#a52c68" stroke-width="0.15" stroke-dasharray="1.5 1">')
    for hinge in model['hinges']:
        a, b = hinge['a']*scale, hinge['b']*scale
        lines.append(f'<path d="M{a[0]:.8g},{a[1]:.8g}L{b[0]:.8g},{b[1]:.8g}"/>')
    lines.append('</g><g font-family="sans-serif" font-size="2" fill="#222">')
    for face in model['faces']:
        centre = face.points.mean(axis=0)*scale
        lines.append(f'<text x="{centre[0]:.8g}" y="{centre[1]:.8g}">{escape(face.name)}</text>')
    lines.append('</g></svg>')
    return '\n'.join(lines).encode()


def mesh_package(frame, options):
    model = fold_model(frame, options)
    obj = ['# NetFold rigid paper shell. Coordinates are millimetres.', 'mtllib paper.mtl']
    textures = []
    panels = []
    index = 1
    for face, vertices in zip(model['faces'], model['vertices']):
        obj.append('g '+face.name.replace(' ', '_'))
        for vertex in vertices:
            obj.append('v '+' '.join(f'{x:.10g}' for x in vertex))
        for x, y in face.points:
            textures.append(f'vt {x/(frame.shape[1]-1):.10g} {1-y/(frame.shape[0]-1):.10g}')
        panels.append((face, index))
        index += len(vertices)
    obj.extend(textures)
    for face, start in panels:
        obj.extend(['g '+face.name.replace(' ', '_'), 'usemtl printed_front'])
        for t in range(1, len(face.points)-1):
            indices = [start, start+t, start+t+1]
            obj.append('f '+' '.join(f'{i}/{i}' for i in indices))
    image = BytesIO()
    Image.fromarray(frame.rgb).save(image, format='PNG')
    support = BytesIO()
    Image.fromarray(np.uint8(frame.valid)*255).save(support, format='PNG')
    record = {'units': 'millimetres', 'zero_thickness': True,
              'texture_source': frame.metadata.original_sha256,
              'support_file': 'original-support.png', 'parameters': options,
              'limitations': ['Convex rigid panels', 'Texture references the observed original raster',
                              'Hidden or unsupported original paper is not measured']}
    output = BytesIO()
    with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        def add(name, raw):
            entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            archive.writestr(entry, raw)
        add('shell.obj', '\n'.join(obj)+'\n')
        add('paper.mtl', 'newmtl printed_front\nKd 1 1 1\nmap_Kd original-texture.png\n')
        add('original-texture.png', image.getvalue())
        add('original-support.png', support.getvalue())
        add('cut-guide.svg', net_svg(frame, options))
        add('shell-source.json', json.dumps(record, ensure_ascii=False, indent=2))
    return output.getvalue()


def mark_distance(frame, options):
    from .paper import transformed
    model = fold_model(frame, options)
    requested = sequence(options.get('paper_points', [[205, 200], [295, 200]]), 'Two original paper marks', 2, 2)
    positions = []
    originals = []
    for raw in requested:
        pair = sequence(raw, 'Original paper point', 2, 2)
        x = value_range(pair[0], 'Paper mark x', 0, frame.shape[1]-1)
        y = value_range(pair[1], 'Paper mark y', 0, frame.shape[0]-1)
        observed = bool(frame.valid[int(round(y)), int(round(x))])
        faces = [(i, face) for i, face in enumerate(model['faces']) if face.mask[int(round(y)), int(round(x))]]
        if not faces:
            raise InputError('Both measurement marks must lie on marked paper faces.')
        choices = [transformed(np.array([[x, y]])*model['scale'], model['matrices'][i])[0] for i, _ in faces]
        spread = max(float(np.linalg.norm(p-choices[0])) for p in choices)
        if spread > 1e-6:
            raise InputError('This crease mark has incompatible folded positions; resolve the net loop first.')
        originals.append({'original_site': [x, y], 'supported': observed,
                          'faces': [face.name for _, face in faces],
                          'original_rgb': frame.rgb[int(round(y)), int(round(x))].tolist() if observed else None,
                          'folded_position_mm': choices[0].tolist()})
        positions.append(choices[0])
    measured = all(row['supported'] for row in originals)
    distance = float(np.linalg.norm(positions[1]-positions[0]))
    straight_flat = float(np.linalg.norm(np.array(requested[1])-np.array(requested[0]))*model['scale'])
    return {'title': 'Two original marks after folding', 'marks': originals,
            'statistics': {'folded_straight_distance_mm': distance if measured else None,
                           'planar_coordinate_distance_mm': straight_flat,
                           'both_marks_observed': measured},
            'scope': 'Euclidean distance between declared original points; no paper-surface geodesic or hidden mark inference.'}, source_arrays(frame, model['faces'])
