"""Normal image-backed operations on a user-marked polyhedral paper net."""
import math
import numpy as np
from PIL import Image, ImageDraw

from .paper import (default_faces, face_mask, fold_model, matching_hinges, read_faces,
                    signed_area, source_arrays, transformed, vertex_report)
from .projection import camera_basis, crossings, render_shell
from .values import InputError, integer, sequence, value_range


def compact_model(model):
    points = np.concatenate(model['vertices'])
    return {'base_face': model['faces'][model['base']].name,
            'faces': vertex_report(model), 'cycle_checks': model['cycles'],
            'bounds_mm': [points.min(axis=0).tolist(), points.max(axis=0).tolist()],
            'paper_scale_mm_per_pixel': model['scale'],
            'model': 'Rigid zero-thickness convex faces, fully shared straight hinges'}


def net_layout(frame, options):
    faces = read_faces(frame, options)
    scale = value_range(options.get('mm_per_pixel', frame.metadata.mm_per_pixel), 'Paper scale', .001, 10)
    rows = []
    for face in faces:
        used = face.mask & frame.valid
        total = int(face.mask.sum())
        rows.append({'face': face.name, 'area_mm2': signed_area(face.points)*scale**2,
                     'original_polygon': face.points.tolist(), 'measured_pixels': int(used.sum()),
                     'supported_fraction': float(used.sum()/total),
                     'mean_rgb': frame.rgb[used].mean(axis=0).tolist() if used.any() else None})
    return {'title': 'Original paper faces', 'faces': rows,
            'statistics': {'faces': len(faces), 'total_paper_area_mm2': sum(row['area_mm2'] for row in rows)},
            'geometry_source': 'User-marked vertices in the original camera grid, not inferred hidden paper'}, source_arrays(frame, faces)


def crease_ledger(frame, options):
    faces = read_faces(frame, options)
    scale = frame.metadata.mm_per_pixel
    rows = []
    mark = np.zeros(frame.shape, dtype=bool)
    for hinge in matching_hinges(faces):
        length = float(np.linalg.norm(hinge['b']-hinge['a']))
        fraction = np.linspace(0, 1, max(2, int(np.ceil(length))+1))
        pts = np.rint(hinge['a'][None, :]+fraction[:, None]*(hinge['b']-hinge['a'])).astype(int)
        valid = frame.valid[pts[:, 1], pts[:, 0]]
        mark[pts[:, 1], pts[:, 0]] = valid
        codes = frame.rgb[pts[:, 1], pts[:, 0]]
        rows.append({'hinge': hinge['id'], 'original_endpoints': [hinge['a'].tolist(), hinge['b'].tolist()],
                     'length_mm': length*scale, 'measured_stations': int(valid.sum()),
                     'stations': [{'x': int(x), 'y': int(y), 'supported': bool(v),
                                   'rgb': c.tolist() if v else None} for (x, y), v, c in zip(pts, valid, codes)]})
    arrays = source_arrays(frame, faces)
    arrays['path'] = mark
    return {'title': 'Physical hinge ledger', 'hinges': rows,
            'statistics': {'hinges': len(rows), 'crease_length_mm': sum(row['length_mm'] for row in rows)}}, arrays


def folded_pose(frame, options):
    model = fold_model(frame, options)
    return {'title': 'Rigid folded shell', **compact_model(model),
            'statistics': {'faces': len(model['faces']), 'hinges': len(model['hinges'])}}, source_arrays(frame, model['faces'])


def boundary_edges(model):
    hinges = {tuple(sorted((tuple(h['a']), tuple(h['b'])))) for h in model['hinges']}
    result = []
    for i, face in enumerate(model['faces']):
        for k, (a, b) in enumerate(face.edges):
            if tuple(sorted((tuple(a), tuple(b)))) not in hinges:
                result.append({'id': face.name+':'+str(k), 'face': i,
                               'points': transformed(np.array([a, b])*model['scale'], model['matrices'][i]),
                               'original_points': np.array([a, b])})
    return result


def seam_check(frame, options):
    model = fold_model(frame, options)
    edges = boundary_edges(model)
    tolerance = value_range(options.get('seam_tolerance_mm', .05), 'Seam tolerance (mm)', .0001, 100)
    rows = []
    for i, first in enumerate(edges):
        candidates = []
        for second in edges:
            if first['face'] == second['face']:
                continue
            direct = np.linalg.norm(first['points']-second['points'], axis=1)
            reverse = np.linalg.norm(first['points']-second['points'][::-1], axis=1)
            gap = float(min(direct.max(), reverse.max()))
            candidates.append((gap, second['id']))
        candidates.sort()
        best = candidates[0] if candidates else (None, None)
        rows.append({'edge': first['id'], 'nearest_other_edge': best[1], 'maximum_endpoint_gap_mm': best[0],
                     'within_tolerance': best[0] is not None and best[0] <= tolerance})
    return {'title': 'Free-edge seam fit', 'seams': rows, 'tolerance_mm': tolerance,
            'statistics': {'free_edges': len(rows), 'unclosed_edges': sum(not r['within_tolerance'] for r in rows)},
            'scope': 'Nearest full-edge endpoint fit, no automatic glue or manufacturing claim'}, source_arrays(frame, model['faces'])


def folded_view(frame, options):
    model, arrays, view = render_shell(frame, options)
    return {'title': 'Source-textured folded view', 'view': view, **compact_model(model),
            'statistics': {'visible_pixels': view['visible_pixels'], 'supported_visible_pixels': view['supported_visible_pixels']}}, arrays


def surface_probe(frame, options):
    model, arrays, view = render_shell(frame, options)
    x = integer(options.get('view_x', frame.shape[1]//2), 'View x', 0, frame.shape[1]-1)
    y = integer(options.get('view_y', frame.shape[0]//2), 'View y', 0, frame.shape[0]-1)
    index = int(arrays['face_index'][y, x])
    report = {'title': 'Folded print source probe', 'view_site': [x, y], 'view': view}
    if index < 0:
        report['observation'] = {'state': 'no_projected_paper'}
    else:
        sx, sy = int(arrays['source_x'][y, x]), int(arrays['source_y'][y, x])
        valid = bool(frame.valid[sy, sx])
        normal = model['normals'][index]
        report['observation'] = {'state': 'measured' if valid else 'missing_original', 'face': model['faces'][index].name,
                                 'original_site': [sx, sy], 'rgb': frame.rgb[sy, sx].tolist() if valid else None,
                                 'front_visible': float(np.dot(normal, camera_basis(options)[2])) >= 0}
    return report, arrays


def collision_check(frame, options):
    model = fold_model(frame, options)
    contacts = crossings(model)
    return {'title': 'Strict interior shell crossings', 'crossings': contacts, **compact_model(model),
            'statistics': {'crossing_face_pairs': len(contacts)},
            'scope': 'Strict transverse intersections. Coplanar overlaps and finite thickness are outside this normal check.'}, source_arrays(frame, model['faces'])


def angle_ledger(frame, options):
    model = fold_model(frame, options)
    rows = []
    for hinge in model['hinges']:
        a, b = hinge['first'], hinge['second']
        cosine = np.clip(float(np.dot(model['normals'][a], model['normals'][b])), -1, 1)
        rows.append({'hinge': hinge['id'], 'normal_separation_degrees': math.degrees(math.acos(cosine)),
                     'first_normal': model['normals'][a].tolist(), 'second_normal': model['normals'][b].tolist()})
    return {'title': 'Folded face-angle measurement', 'angles': rows,
            'statistics': {'hinges': len(rows)}}, source_arrays(frame, model['faces'])


def cut_guide(frame, options):
    model = fold_model(frame, options)
    image = Image.new('RGB', (frame.shape[1], frame.shape[0]), 'white')
    draw = ImageDraw.Draw(image)
    free = boundary_edges(model)
    for edge in free:
        draw.line([tuple(p) for p in edge['original_points']], fill=(30, 30, 30), width=2)
    for hinge in model['hinges']:
        a, b = hinge['a'], hinge['b']
        for start in np.arange(0, 1, .1):
            end = min(1, start+.055)
            draw.line([tuple(a+start*(b-a)), tuple(a+end*(b-a))], fill=(150, 40, 90), width=2)
    rgb = np.asarray(image)
    arrays = {'main': np.mean(rgb, axis=2), 'support': frame.valid.copy(),
              'paper_red': rgb[:, :, 0].astype(np.int16), 'paper_green': rgb[:, :, 1].astype(np.int16), 'paper_blue': rgb[:, :, 2].astype(np.int16)}
    return {'title': 'Original-scale cut and crease guide',
            'cut_edges': [{'edge': row['id'], 'original_points': row['original_points'].tolist()} for row in free],
            'crease_edges': [{'hinge': row['id'], 'original_points': [row['a'].tolist(), row['b'].tolist()]} for row in model['hinges']],
            'mm_per_pixel': model['scale'], 'statistics': {'cut_edges': len(free), 'crease_edges': len(model['hinges'])},
            'print_instruction': 'Maintain the declared physical pixel scale. Solid black means cut; magenta dash means crease.'}, arrays


def fold_motion(frame, options):
    count = integer(options.get('motion_steps', 7), 'Sampled folding stations', 2, 25)
    rows = []
    worst = 0
    for fraction in np.linspace(0, 1, count):
        model = fold_model(frame, options | {'fold_fraction': float(fraction)})
        pairs = crossings(model)
        worst = max(worst, len(pairs))
        rows.append({'fold_fraction': float(fraction), 'crossing_face_pairs': pairs,
                     'vertices': vertex_report(model)})
    final, arrays, view = render_shell(frame, options)
    return {'title': 'Sampled simultaneous fold motion', 'stations': rows,
            'statistics': {'sampled_stations': count, 'maximum_crossing_pairs': worst},
            'scope': 'All hinges move by the same normalized fraction. Clear sample stations do not prove a continuous collision-free path.'}, arrays


def silhouette_compare(first, second, options):
    model, arrays, view = render_shell(first, options)
    if second.shape != first.shape:
        raise InputError('The independent view must use the same orthographic display raster.')
    predicted = arrays['selection']
    luma = second.rgb.astype(float).mean(axis=2)
    threshold = value_range(options.get('silhouette_dark_max', 210), 'Independent paper silhouette code', 0, 254)
    measured = luma < threshold
    shared = second.valid
    union = (predicted | measured) & shared
    common = predicted & measured & shared
    delta = (predicted != measured) & shared
    arrays['uncertain'] = delta
    return {'title': 'Independent shell silhouette comparison', 'view': view,
            'statistics': {'measured_pixels': int(shared.sum()), 'differing_measured_pixels': int(delta.sum()),
                           'intersection_over_union': float(common.sum()/union.sum()) if union.any() else None,
                           'unmeasured_pixels': int((~shared).sum())},
            'scope': 'Direct same-grid outer-occupancy comparison. It does not certify hidden faces or physical assembly identity.'}, arrays
