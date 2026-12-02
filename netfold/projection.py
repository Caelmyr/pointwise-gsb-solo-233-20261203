"""Orthographic, source-resolved rasterization of a finite paper shell."""
import math
import numpy as np

from .paper import fold_model
from .values import InputError, integer, value_range


def camera_basis(options):
    azimuth = math.radians(value_range(options.get('azimuth_degrees', 35), 'View azimuth', -360, 360))
    elevation = math.radians(value_range(options.get('elevation_degrees', 25), 'View elevation', -89, 89))
    right = np.array([math.cos(azimuth), -math.sin(azimuth), 0.])
    forward = np.array([math.sin(azimuth)*math.cos(elevation), math.cos(azimuth)*math.cos(elevation),
                        math.sin(elevation)])
    up = np.cross(forward, right)
    return np.stack([right, up, forward])


def render_shell(frame, options, model=None):
    model = model or fold_model(frame, options)
    basis = camera_basis(options)
    vertices = [points@basis.T for points in model['vertices']]
    extent = np.concatenate(vertices)
    low, high = extent[:, :2].min(axis=0), extent[:, :2].max(axis=0)
    span = np.maximum(high-low, 1e-9)
    margin = integer(options.get('view_margin_px', 35), 'View margin', 5, 120)
    height, width = frame.shape
    factor = min((width-2*margin)/span[0], (height-2*margin)/span[1])
    if factor <= 0:
        raise InputError('The display must have room for the selected margin.')
    centre = (low+high)/2
    projected = []
    for points in vertices:
        result = points.copy()
        result[:, 0] = (points[:, 0]-centre[0])*factor+width/2
        result[:, 1] = height/2-(points[:, 1]-centre[1])*factor
        projected.append(result)
    depth = np.full(frame.shape, -np.inf)
    owner = np.full(frame.shape, -1, dtype=np.int16)
    origin_x = np.full(frame.shape, -1, dtype=np.int32)
    origin_y = np.full(frame.shape, -1, dtype=np.int32)
    rgb = np.full((*frame.shape, 3), 242, dtype=np.uint8)
    support = np.zeros(frame.shape, dtype=bool)
    for index, face in enumerate(model['faces']):
        poly = projected[index]
        for t in range(1, len(poly)-1):
            corners = [0, t, t+1]
            triangle = poly[corners]
            determinant = np.linalg.det(np.column_stack([triangle[1, :2]-triangle[0, :2], triangle[2, :2]-triangle[0, :2]]))
            if abs(determinant) < 1e-9:
                continue
            xmin = max(0, int(np.floor(triangle[:, 0].min())))
            xmax = min(width-1, int(np.ceil(triangle[:, 0].max())))
            ymin = max(0, int(np.floor(triangle[:, 1].min())))
            ymax = min(height-1, int(np.ceil(triangle[:, 1].max())))
            if xmax < xmin or ymax < ymin:
                continue
            yy, xx = np.mgrid[ymin:ymax+1, xmin:xmax+1]
            coordinates = np.stack([xx-triangle[0, 0], yy-triangle[0, 1]], axis=-1)
            transform = np.column_stack([triangle[1, :2]-triangle[0, :2], triangle[2, :2]-triangle[0, :2]])
            weights = coordinates@np.linalg.inv(transform).T
            u, v = weights[..., 0], weights[..., 1]
            inside = (u >= -1e-8) & (v >= -1e-8) & (u+v <= 1+1e-8)
            z = (1-u-v)*triangle[0, 2]+u*triangle[1, 2]+v*triangle[2, 2]
            region = np.s_[ymin:ymax+1, xmin:xmax+1]
            take = inside & (z > depth[region]+1e-8)
            if not np.any(take):
                continue
            source = face.points[corners]
            sx = np.rint((1-u-v)*source[0, 0]+u*source[1, 0]+v*source[2, 0]).astype(int)
            sy = np.rint((1-u-v)*source[0, 1]+u*source[1, 1]+v*source[2, 1]).astype(int)
            sx = np.clip(sx, 0, width-1)
            sy = np.clip(sy, 0, height-1)
            measured = frame.valid[sy, sx]
            facing_front = float(np.dot(model['normals'][index], basis[2])) >= 0
            colour = frame.rgb[sy, sx].copy()
            if not facing_front:
                colour[:] = [215, 209, 191]
            colour[~measured] = [91, 101, 111]
            depth[region][take] = z[take]
            owner[region][take] = index
            origin_x[region][take] = sx[take]
            origin_y[region][take] = sy[take]
            rgb[region][take] = colour[take]
            support[region][take] = measured[take]
    visible = owner >= 0
    depth[~visible] = 0
    return model, {'main': depth, 'support': support, 'selection': visible,
                   'face_index': owner, 'source_x': origin_x, 'source_y': origin_y,
                   'paper_red': rgb[:, :, 0].astype(np.int16), 'paper_green': rgb[:, :, 1].astype(np.int16), 'paper_blue': rgb[:, :, 2].astype(np.int16)}, {
                       'camera_basis': np.round(basis, 8).tolist(), 'display_pixels_per_mm': float(factor),
                       'display_centroid_mm': centre.tolist(), 'visible_pixels': int(visible.sum()),
                       'supported_visible_pixels': int(support.sum()), 'camera_model': 'orthographic',
                       'front_is_printed': True, 'back_is_plain_paper': True}


def ray_triangle(a, b, triangle):
    direction = b-a
    edge1, edge2 = triangle[1]-triangle[0], triangle[2]-triangle[0]
    h = np.cross(direction, edge2)
    det = float(np.dot(edge1, h))
    if abs(det) < 1e-10:
        return None
    inv = 1/det
    s = a-triangle[0]
    u = inv*float(np.dot(s, h))
    if u < 1e-7 or u > 1-1e-7:
        return None
    q = np.cross(s, edge1)
    v = inv*float(np.dot(direction, q))
    t = inv*float(np.dot(edge2, q))
    if v <= 1e-7 or u+v >= 1-1e-7 or t <= 1e-7 or t >= 1-1e-7:
        return None
    return a+t*direction


def crossings(model):
    intersections = []
    for i, first in enumerate(model['vertices']):
        for j, second in enumerate(model['vertices'][i+1:], i+1):
            points = []
            for polygon, target in ((first, second), (second, first)):
                for a, b in zip(polygon, np.roll(polygon, -1, axis=0)):
                    for t in range(1, len(target)-1):
                        point = ray_triangle(a, b, target[[0, t, t+1]])
                        if point is not None:
                            points.append(np.round(point, 8).tolist())
            if points:
                intersections.append({'first': model['faces'][i].name, 'second': model['faces'][j].name,
                                      'crossing_points_mm': points})
    return intersections
