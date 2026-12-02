"""Planar paper faces, explicitly marked hinges and rigid shell geometry."""
from collections import deque
from dataclasses import dataclass
import math
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from .values import InputError, integer, mapping, sequence, value_range


CELLS = [('floor', 1, 1), ('left', 0, 1), ('right', 2, 1), ('back', 1, 0), ('front', 1, 2), ('lid', 1, 3)]


def default_faces():
    return [{"id": name, "points": [[70+90*x, 65+90*y], [160+90*x, 65+90*y],
                                     [160+90*x, 155+90*y], [70+90*x, 155+90*y]]}
            for name, x, y in CELLS]


def signed_area(points):
    return float(np.sum(points[:, 0]*np.roll(points[:, 1], -1)-points[:, 1]*np.roll(points[:, 0], -1))/2)


def cross2(a, b):
    return float(a[0]*b[1]-a[1]*b[0])


def on_segment(p, a, b, eps=1e-7):
    return abs(cross2(b-a, p-a)) <= eps and float(np.dot(p-a, p-b)) <= eps


def segments_cross(a, b, c, d):
    first = cross2(b-a, c-a)*cross2(b-a, d-a)
    second = cross2(d-c, a-c)*cross2(d-c, b-c)
    return first < -1e-10 and second < -1e-10


@dataclass(frozen=True)
class Face:
    name: str
    points: np.ndarray
    mask: np.ndarray

    @property
    def edges(self):
        return list(zip(self.points, np.roll(self.points, -1, axis=0)))


def face_mask(points, shape):
    image = Image.new('1', (shape[1], shape[0]))
    ImageDraw.Draw(image).polygon([tuple(p) for p in points], fill=1)
    return np.asarray(image, dtype=bool)


def read_faces(frame, options):
    supplied = sequence(options.get('faces', default_faces()), 'Paper faces', 1, 24)
    faces = []
    names = set()
    for index, raw in enumerate(supplied):
        raw = mapping(raw, 'Paper face')
        name = raw.get('id')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,39}', name) or name in names:
            raise InputError('Each face needs a different short name.')
        names.add(name)
        points = np.asarray([[value_range(v, 'Face coordinate', 0, max(frame.shape)) for v in
                              sequence(p, 'Face point', 2, 2)]
                             for p in sequence(raw.get('points'), 'Face polygon', 3, 12)], dtype=float)
        if np.any(points[:, 0] >= frame.shape[1]) or np.any(points[:, 1] >= frame.shape[0]):
            raise InputError('Every paper vertex must be inside the original photograph.')
        edge_lengths = np.linalg.norm(np.roll(points, -1, axis=0)-points, axis=1)
        if float(edge_lengths.min()) < 1:
            raise InputError('Every marked paper edge must span at least one source pixel.')
        if len({tuple(p) for p in points}) != len(points):
            raise InputError('A paper face cannot repeat a vertex.')
        if signed_area(points) <= 1e-6:
            raise InputError('Faces must have positive area and the same clockwise screen orientation.')
        turns = [cross2(points[(i+1)%len(points)]-points[i], points[(i+2)%len(points)]-points[(i+1)%len(points)]) for i in range(len(points))]
        if min(turns) < -1e-7:
            raise InputError('This normal workbench accepts convex paper panels.')
        for i in range(len(points)):
            for j in range(i+2, len(points)):
                if i == 0 and j == len(points)-1:
                    continue
                if segments_cross(points[i], points[(i+1) % len(points)], points[j], points[(j+1) % len(points)]):
                    raise InputError('A paper face cannot cross itself.')
        faces.append(Face(name, points, face_mask(points, frame.shape)))
    occupied = np.zeros(frame.shape, dtype=int)
    for face in faces:
        # Boundary pixels belong to both faces at a physical crease.
        inset = np.asarray(Image.fromarray(face.mask).filter(ImageFilter.MinFilter(3)))
        if np.any((occupied > 0) & inset):
            raise InputError('Paper face interiors cannot overlap in the source net.')
        occupied += inset
    return faces


def matching_hinges(faces):
    hinges = []
    for i, first in enumerate(faces):
        for j, second in enumerate(faces[i+1:], i+1):
            for a, b in first.edges:
                for c, d in second.edges:
                    if np.allclose(a, d, atol=1e-6) and np.allclose(b, c, atol=1e-6):
                        hinges.append({'first': i, 'second': j, 'a': a, 'b': b,
                                       'id': first.name+' / '+second.name})
    return hinges


def rotation_about(a, b, angle):
    axis = b-a
    length = np.linalg.norm(axis)
    if length <= 1e-10:
        raise InputError('A hinge needs two different physical ends.')
    x, y, z = axis/length
    skew = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    turn = np.eye(3)+math.sin(angle)*skew+(1-math.cos(angle))*(skew@skew)
    result = np.eye(4)
    result[:3, :3] = turn
    result[:3, 3] = a-turn@a
    return result


def transformed(points, matrix):
    points = np.asarray(points)
    spatial = np.column_stack([points, np.zeros(len(points))]) if points.shape[1] == 2 else points
    return spatial@matrix[:3, :3].T+matrix[:3, 3]


def fold_model(frame, options):
    faces = read_faces(frame, options)
    hinges = matching_hinges(faces)
    base_name = options.get('base_face', faces[0].name)
    names = [face.name for face in faces]
    if base_name not in names:
        raise InputError('Choose an existing base face.')
    scale = value_range(options.get('mm_per_pixel', frame.metadata.mm_per_pixel), 'Paper scale (mm/px)', .001, 10)
    angles = mapping(options.get('hinge_degrees', {}), 'Signed hinge angles')
    unknown = set(angles)-{h['id'] for h in hinges}
    if unknown:
        raise InputError('An angle names an unknown hinge.')
    default = value_range(options.get('fold_degrees', 90), 'Default hinge angle', -180, 180)
    progress = value_range(options.get('fold_fraction', 1), 'Fold fraction', 0, 1)
    graph = {i: [] for i in range(len(faces))}
    for hinge in hinges:
        graph[hinge['first']].append((hinge['second'], hinge, 1))
        graph[hinge['second']].append((hinge['first'], hinge, -1))
    base = names.index(base_name)
    matrices = {base: np.eye(4)}
    queue = deque([base])
    parent = {}
    cycles = []
    while queue:
        current = queue.popleft()
        for other, hinge, sign in graph[current]:
            angle = math.radians(value_range(angles.get(hinge['id'], default), 'Hinge angle', -180, 180))*progress
            a = np.r_[hinge['a']*scale, 0.]
            b = np.r_[hinge['b']*scale, 0.]
            candidate = matrices[current]@rotation_about(a, b, sign*angle)
            if other in matrices:
                if parent.get(current) != other and parent.get(other) != current:
                    error = float(np.max(np.linalg.norm(transformed(faces[other].points*scale, candidate)-
                                                        transformed(faces[other].points*scale, matrices[other]), axis=1)))
                    cycles.append({'hinge': hinge['id'], 'closure_error_mm': error})
                continue
            parent[other] = current
            matrices[other] = candidate
            queue.append(other)
    if len(matrices) != len(faces):
        raise InputError('Every face must connect to the chosen base through a whole shared edge.')
    vertices = [transformed(face.points*scale, matrices[i]) for i, face in enumerate(faces)]
    normals = [matrices[i][:3, 2] for i in range(len(faces))]
    return {'faces': faces, 'hinges': hinges, 'matrices': matrices, 'vertices': vertices,
            'normals': normals, 'scale': scale, 'cycles': cycles, 'base': base, 'parent': parent}


def source_arrays(frame, faces):
    union = np.logical_or.reduce([face.mask for face in faces])
    return {'main': np.mean(frame.rgb.astype(float), axis=2), 'support': frame.valid & union,
            'selection': union & frame.valid}


def vertex_report(model):
    return [{'face': face.name, 'vertices_mm': np.round(vertices, 8).tolist(),
             'front_normal': np.round(normal, 8).tolist(),
             'area_mm2': signed_area(face.points)*model['scale']**2}
            for face, vertices, normal in zip(model['faces'], model['vertices'], model['normals'])]
