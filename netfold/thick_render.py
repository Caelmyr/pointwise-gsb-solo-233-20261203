"""Orthographic rasterization of the adopted thick card solids.

The camera model and projection framing match :mod:`netfold.projection` so a
thick formed preview lands on the exact same raster grid as the declared
independent returns.  Printed front faces sample the original photograph;
planar cut edge surfaces and the plain back of the stock use the work order's
unprinted edge colour, never invented artwork.
"""
import numpy as np
from scipy.spatial import ConvexHull

from .projection import camera_basis
from .thickstock import inverse_affine
from .values import InputError, integer


def render_thick_solids(frame, order, solids, options=None):
    options = options or {}
    camera = order.get("formed_camera") or {}
    default_azimuth, default_elevation = _printed_side_view(solids, order["base_face"])
    view = {
        "azimuth_degrees": options.get("azimuth_degrees", camera.get("azimuth_degrees", default_azimuth)),
        "elevation_degrees": options.get("elevation_degrees", camera.get("elevation_degrees", default_elevation)),
        "view_margin_px": options.get("view_margin_px", camera.get("view_margin_px", 35)),
    }
    basis = camera_basis(view)
    height, width = frame.shape
    prisms = list(solids.values())
    all_points = np.vstack([prism["vertices"] for prism in prisms]) @ basis.T
    low, high = all_points[:, :2].min(axis=0), all_points[:, :2].max(axis=0)
    span = np.maximum(high - low, 1e-9)
    margin = integer(view["view_margin_px"], "View margin", 5, 120)
    factor = min((width - 2 * margin) / span[0], (height - 2 * margin) / span[1])
    if factor <= 0:
        raise InputError("The display must have room for the selected margin.")
    centre = (low + high) / 2
    edge_rgb = np.asarray(order["returned_unprinted_edge_rgb"], dtype=int)
    scale = order["mm_per_pixel"]

    depth = np.full(frame.shape, -np.inf)
    owner = np.full(frame.shape, -1, dtype=np.int16)
    source_x = np.full(frame.shape, -1, dtype=np.int32)
    source_y = np.full(frame.shape, -1, dtype=np.int32)
    rgb = np.full((*frame.shape, 3), 242, dtype=np.uint8)
    support = np.zeros(frame.shape, dtype=bool)
    bare = np.zeros(frame.shape, dtype=bool)
    material = np.full(frame.shape, "background", dtype=object)
    names = list(solids)

    for face_index, (name, prism) in enumerate(solids.items()):
        vertices = prism["vertices"]
        hull = ConvexHull(vertices)
        projected = _project(vertices, basis, factor, centre, width, height)
        inverse, offset = inverse_affine(prism["matrix"])
        for triangle in hull.simplices:
            world = vertices[triangle]
            screen = projected[triangle]
            determinant = np.linalg.det(np.column_stack(
                [screen[1, :2] - screen[0, :2], screen[2, :2] - screen[0, :2]]))
            if abs(determinant) < 1e-9:
                continue
            xmin = max(0, int(np.floor(screen[:, 0].min())))
            xmax = min(width - 1, int(np.ceil(screen[:, 0].max())))
            ymin = max(0, int(np.floor(screen[:, 1].min())))
            ymax = min(height - 1, int(np.ceil(screen[:, 1].max())))
            if xmax < xmin or ymax < ymin:
                continue
            yy, xx = np.mgrid[ymin:ymax + 1, xmin:xmax + 1]
            coords = np.stack([xx - screen[0, 0], yy - screen[0, 1]], axis=-1)
            transform = np.column_stack(
                [screen[1, :2] - screen[0, :2], screen[2, :2] - screen[0, :2]])
            weights = coords @ np.linalg.inv(transform).T
            u, v = weights[..., 0], weights[..., 1]
            inside = (u >= -1e-8) & (v >= -1e-8) & (u + v <= 1 + 1e-8)
            z = (1 - u - v) * screen[0, 2] + u * screen[1, 2] + v * screen[2, 2]
            region = np.s_[ymin:ymax + 1, xmin:xmax + 1]
            take = inside & (z > depth[region] + 1e-8)
            if not np.any(take):
                continue
            frontness = max(abs((world[k] - prism["front"][0]) @ prism["normal"]) for k in range(3))
            is_front = frontness < 1e-7
            if is_front:
                barycentric = np.stack([1 - u - v, u, v], axis=-1)[take]
                net_world = barycentric @ world
                flat = net_world @ inverse.T + offset
                net_px = np.rint(flat[:, :2] / scale).astype(int)
                sx = np.clip(net_px[:, 0], 0, width - 1)
                sy = np.clip(net_px[:, 1], 0, height - 1)
                measured = frame.valid[sy, sx]
                colour = frame.rgb[sy, sx].copy()
                colour[~measured] = [91, 101, 111]
                support[region][take] = measured
                source_x[region][take] = sx
                source_y[region][take] = sy
                material[region][take] = np.where(measured, "printed_front", "unsupported_front")
                bare[region][take] = False
            else:
                colour = np.tile(edge_rgb, (int(take.sum()), 1))
                support[region][take] = True
                material[region][take] = "unprinted_edge"
                bare[region][take] = True
            depth[region][take] = z[take]
            owner[region][take] = face_index
            rgb[region][take] = colour
    visible = owner >= 0
    depth[~visible] = 0
    arrays = {
        "main": depth, "support": support, "selection": visible, "bare_substrate": bare,
        "face_index": owner, "source_x": source_x, "source_y": source_y,
        "paper_red": rgb[:, :, 0].astype(np.int16),
        "paper_green": rgb[:, :, 1].astype(np.int16),
        "paper_blue": rgb[:, :, 2].astype(np.int16),
    }
    view_record = {
        "camera_basis": np.round(basis, 8).tolist(), "display_pixels_per_mm": float(factor),
        "display_centroid_mm": centre.tolist(), "camera_model": "orthographic",
        "azimuth_degrees": view["azimuth_degrees"], "elevation_degrees": view["elevation_degrees"],
        "visible_pixels": int(visible.sum()),
        "unprinted_edge_pixels": int(bare.sum()),
        "face_order": names, "front_is_printed": True,
        "edge_is_unprinted_stock": True, "edge_rgb": edge_rgb.tolist(),
    }
    return arrays, view_record, material


def _project(points, basis, factor, centre, width, height):
    projected = points @ basis.T
    result = projected.copy()
    result[:, 0] = (projected[:, 0] - centre[0]) * factor + width / 2
    result[:, 1] = height / 2 - (projected[:, 1] - centre[1]) * factor
    return result


def _printed_side_view(solids, base_face):
    """Pick an azimuth that faces the printed fronts when no fixture is declared."""
    base = solids[base_face]
    mean_normal = np.mean([prism["normal"] for prism in solids.values()], axis=0)
    direction = base["normal"] + mean_normal
    azimuth = float(np.degrees(np.arctan2(direction[1], direction[0])))
    return azimuth, 25.0
