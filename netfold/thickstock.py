"""Thick card-stock trihedral corner adoption.

The normal paper model is a zero-thickness printed surface.  Real card stock
occupies a full prism behind every printed face, and those prisms interpenetrate
along the trihedral corner edges once the panels are folded.  This module plans
*relief cuts* that:

* keep the floor (base) panel and its original print completely untouched,
* only trim the two wall panels,
* use planar through-cuts whose cut plane is perpendicular to the trimmed
  panel's printed face (so the cut edge surface stays normal to the print),
* keep the full stock thickness behind every surviving original point,
* remove every solid interpenetration without shrinking the outer envelope or
  moving, stretching or repainting the original print.

Every cut is derived from the intersection line of the two blocking inner
(back) stock surfaces, so the rule works for the measured 90 degree corner and
for the separate 60 degree interior angle order with per-face thickness.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import combinations

import numpy as np
from PIL import Image, ImageDraw
from scipy.spatial import ConvexHull

from .paper import fold_model
from .values import InputError, mapping, sequence, value_range


# --------------------------------------------------------------------------- #
# Work order handling
# --------------------------------------------------------------------------- #

def normalize_work_order(raw):
    """Validate a corner card work order and return a normalized plain dict."""
    card = mapping(raw, "Thick corner work order")
    normal = mapping(card.get("normal_options", card), "Normal fold options")
    faces = sequence(normal.get("faces"), "Work order faces", 3, 12)
    parsed_faces = []
    names = []
    for item in faces:
        face = mapping(item, "Work order face")
        name = face.get("id")
        if not isinstance(name, str) or not name or name in names:
            raise InputError("Each work order face needs a unique id.")
        points = sequence(face.get("points"), "Work order face polygon", 3, 12)
        polygon = []
        for point in points:
            pair = sequence(point, "Face point", 2, 2)
            polygon.append([value_range(pair[0], "Face x", 0, 4096),
                            value_range(pair[1], "Face y", 0, 4096)])
        parsed_faces.append({"id": name, "points": polygon})
        names.append(name)
    base_face = card.get("base_face", names[0])
    if base_face not in names:
        raise InputError("The work order base face must be one of the faces.")
    thickness_raw = card.get("stock_thickness_mm")
    if isinstance(thickness_raw, (int, float)) and not isinstance(thickness_raw, bool):
        thicknesses = {name: value_range(thickness_raw, "Stock thickness", 0.001, 50)
                       for name in names}
    elif isinstance(thickness_raw, Mapping):
        thicknesses = {}
        for name in names:
            if name not in thickness_raw:
                raise InputError(f"Missing stock thickness for face {name}.")
            thicknesses[name] = value_range(thickness_raw[name], f"Stock thickness of {name}", 0.001, 50)
    else:
        raise InputError("stock_thickness_mm must be a number or a per-face object.")
    scale = value_range(card.get("mm_per_pixel"), "Work order scale (mm/px)", 0.001, 10)
    fold_degrees = value_range(normal.get("fold_degrees", 90), "Default hinge angle", -180, 180)
    options = {"faces": parsed_faces, "base_face": base_face,
               "fold_degrees": fold_degrees, "mm_per_pixel": scale}
    hinge = normal.get("hinge_degrees")
    if hinge is not None:
        given = mapping(hinge, "Hinge angles")
        options["hinge_degrees"] = {key: value_range(value, f"Hinge angle {key}", -180, 180)
                                    for key, value in given.items()}
    extents = card.get("required_outer_extents_mm")
    if extents is not None:
        extents = [value_range(v, "Required outer extent", 0.001, 10000)
                   for v in sequence(extents, "Required outer extents", 1, 6)]
    tolerance = value_range(card.get("outer_fit_tolerance_mm", 0.02),
                            "Outer fit tolerance", 1e-5, 10)
    marks = []
    for raw_mark in sequence(card.get("print_marks", []), "Print marks", 0, 24):
        mark = mapping(raw_mark, "Print mark")
        site = sequence(mark.get("native_xy"), "Print mark pixel", 2, 2)
        rgb = sequence(mark.get("rgb"), "Print mark RGB", 3, 3)
        marks.append({
            "face": mark.get("face"),
            "native_xy": [int(site[0]), int(site[1])],
            "rgb": [int(value_range(c, "Print mark channel", 0, 255)) for c in rgb],
            "channel_tolerance": value_range(mark.get("channel_tolerance", 2),
                                             "Print mark tolerance", 0, 64),
        })
    unknown_marks = {mark["face"] for mark in marks if mark["face"] not in names}
    if unknown_marks:
        raise InputError("A print mark references an unknown face.")
    order = {
        "title": str(card.get("title", "Thick card corner")),
        "faces": parsed_faces,
        "base_face": base_face,
        "fold_options": options,
        "thickness_mm": thicknesses,
        "mm_per_pixel": scale,
        "required_outer_extents_mm": extents,
        "outer_fit_tolerance_mm": tolerance,
        "print_marks": marks,
        "formed_views": list(card.get("formed_views", [])),
        "formed_camera": dict(card.get("formed_camera", {})) if card.get("formed_camera") else None,
        "returned_unprinted_edge_rgb": list(card.get("returned_unprinted_edge_rgb", [160, 160, 145])),
        "interior_angle_deg": card.get("interior_angle_deg"),
        "cutting": str(card.get("cutting", "")),
        "stock_direction": str(card.get("stock_direction", "")),
    }
    requested = card.get("vertical_relief_face")
    if requested is not None and requested not in names:
        raise InputError("vertical_relief_face must name a wall face of this work order.")
    order["vertical_relief_face"] = requested
    return order


# --------------------------------------------------------------------------- #
# Convex polyhedron helpers (half-space representation)
# --------------------------------------------------------------------------- #

def unit(vector):
    vector = np.asarray(vector, dtype=float)
    return vector / np.linalg.norm(vector)


def halfspaces(vertices):
    """Convex hull half-spaces as (inward normal, offset) with n . x >= b."""
    hull = ConvexHull(np.asarray(vertices, dtype=float))
    return [(-eq[:3].copy(), float(eq[3])) for eq in hull.equations]


def polytope_from_halfspaces(planes, bound=120.0, eps=1e-8, merge_tol=1e-6):
    """Enumerate vertices of a bounded convex intersection of planes."""
    points = []
    for (n1, b1), (n2, b2), (n3, b3) in combinations(planes, 3):
        matrix = np.array([n1, n2, n3])
        if abs(np.linalg.det(matrix)) < 1e-6:
            continue
        point = np.linalg.solve(matrix, np.array([b1, b2, b3]))
        if not np.all(np.isfinite(point)) or point.min() <= -bound or point.max() >= bound:
            continue
        if all(n @ point >= b - eps for n, b in planes):
            if not any(np.linalg.norm(point - other) < merge_tol for other in points):
                points.append(point)
    return np.array(points, dtype=float) if points else np.empty((0, 3))


def overlap_volume(v1, v2):
    if len(v1) < 4 or len(v2) < 4:
        return 0.0
    points = polytope_from_halfspaces(halfspaces(v1) + halfspaces(v2))
    if len(points) < 4:
        return 0.0
    try:
        return float(ConvexHull(points).volume)
    except Exception:
        return 0.0


def inverse_affine(matrix):
    inverse = np.linalg.inv(matrix[:3, :3])
    return inverse, -inverse @ matrix[:3, 3]


def world_to_net(prism, point, scale):
    inverse, offset = inverse_affine(prism["matrix"])
    flat = inverse @ point + offset
    return flat[:2] / scale


def front_polygon_net(prism, scale, eps=1e-6):
    """Retained printed-face polygon in original source pixel coordinates."""
    inverse, offset = inverse_affine(prism["matrix"])
    points = []
    for point in prism["vertices"]:
        flat = inverse @ point + offset
        if abs(flat[2]) < eps:
            xy = flat[:2] / scale
            if not any(np.linalg.norm(xy - other) < 1e-6 for other in points):
                points.append(xy)
    points = np.array(points)
    if len(points) < 3:
        raise InputError("A relief cut removed the whole printed face.")
    centre = points.mean(axis=0)
    angles = np.arctan2(-(points[:, 1] - centre[1]), points[:, 0] - centre[0])
    return points[np.argsort(angles)]


# --------------------------------------------------------------------------- #
# Relief cut geometry
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class ReliefCut:
    trimmed: str
    blocker: str
    kind: str
    point: np.ndarray
    normal: np.ndarray
    line_direction: np.ndarray
    front_perpendicularity: float

    def record(self):
        return {
            "trimmed_face": self.trimmed,
            "blocking_face": self.blocker,
            "kind": self.kind,
            "cut_point_mm": np.round(self.point, 8).tolist(),
            "cut_normal_mm": np.round(self.normal, 8).tolist(),
            "cut_edge_normal_to_printed_face": bool(self.front_perpendicularity < 1e-6),
            "cut_normal_dot_front_normal": float(np.round(self.front_perpendicularity, 12)),
        }


def inner_plane_line(prism_a, prism_b):
    """Intersection line of the two inner (back of stock) planes."""
    a0 = prism_a["front"][0] - prism_a["thickness"] * prism_a["normal"]
    b0 = prism_b["front"][0] - prism_b["thickness"] * prism_b["normal"]
    direction = unit(np.cross(prism_a["normal"], prism_b["normal"]))
    matrix = np.vstack([prism_a["normal"], prism_b["normal"], direction])
    rhs = np.r_[prism_a["normal"] @ a0, prism_b["normal"] @ b0, 0.0]
    return np.linalg.solve(matrix, rhs), direction


def relief_cut(trimmed, blocker):
    """Cut plane that makes `trimmed` clear `blocker`, normal to its print.

    The plane contains both the shared inner-plane line and the trimmed panel's
    front normal, so its own normal lies inside the printed face: the resulting
    cut edge surface is perpendicular to the original printed face.
    """
    line_point, line_direction = inner_plane_line(blocker, trimmed)
    in_plane_axis = unit(np.cross(line_direction, trimmed["normal"]))
    keep_sign = np.sign(in_plane_axis @ (trimmed["front"].mean(axis=0) - line_point))
    if keep_sign == 0:
        raise InputError("A relief cut is degenerate for this hinge geometry.")
    normal = keep_sign * in_plane_axis
    return ReliefCut(
        trimmed=trimmed["name"], blocker=blocker["name"], kind="planar_through_cut",
        point=line_point, normal=normal, line_direction=line_direction,
        front_perpendicularity=float(abs(normal @ trimmed["normal"])),
    )


def apply_cut(prism, cut):
    plane = (cut.normal, float(cut.normal @ cut.point))
    planes = prism["halfspaces"] + [plane]
    vertices = polytope_from_halfspaces(planes)
    if len(vertices) < 4:
        raise InputError(f"Relief cut on {cut.trimmed} leaves no usable stock.")
    return {**prism, "vertices": vertices, "halfspaces": planes,
            "cuts": prism["cuts"] + [cut]}


# --------------------------------------------------------------------------- #
# Adoption planning
# --------------------------------------------------------------------------- #

def build_prisms(frame, order):
    model = fold_model(frame, order["fold_options"])
    prisms = {}
    for index, face in enumerate(model["faces"]):
        normal = unit(model["normals"][index])
        thickness = order["thickness_mm"][face.name]
        front = np.asarray(model["vertices"][index], dtype=float)
        vertices = np.vstack([front, front - normal * thickness])
        prisms[face.name] = {
            "name": face.name, "front": front, "normal": normal,
            "thickness": thickness, "matrix": model["matrices"][index],
            "source_polygon_px": np.asarray(face.points, dtype=float),
            "vertices": vertices, "halfspaces": halfspaces(vertices), "cuts": [],
        }
    return model, prisms


def hinge_reliefs(prisms, base_face, wall_names):
    records = []
    for wall in wall_names:
        cut = relief_cut(prisms[wall], prisms[base_face])
        prisms[wall] = apply_cut(prisms[wall], cut)
        records.append(cut)
    return records


def copy_solids(prisms):
    return {name: {**prism, "vertices": prism["vertices"].copy(),
                   "halfspaces": list(prism["halfspaces"]), "cuts": list(prism["cuts"])}
            for name, prism in prisms.items()}


def corner_relief_option(prisms, wall_names, trim_face, scale):
    solids = copy_solids(prisms)
    other = wall_names[1] if wall_names[0] == trim_face else wall_names[0]
    cut = relief_cut(solids[trim_face], solids[other])
    solids[trim_face] = apply_cut(solids[trim_face], cut)
    names = list(solids)
    residual = 0.0
    pairs = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            volume = overlap_volume(solids[names[i]]["vertices"], solids[names[j]]["vertices"])
            residual = max(residual, volume)
            pairs.append({"first": names[i], "second": names[j],
                          "interpenetration_mm3": float(np.round(volume, 10))})
    bounds = np.vstack([solid["vertices"] for solid in solids.values()])
    return {
        "trim_face": trim_face, "blocker_face": other, "cut": cut, "solids": solids,
        "residual_interpenetration_mm3": residual,
        "pair_checks": pairs,
        "bounds_min_mm": bounds.min(axis=0), "bounds_max_mm": bounds.max(axis=0),
        "outer_extents_mm": (bounds.max(axis=0) - bounds.min(axis=0)),
        "front_polygons_px": {name: front_polygon_net(solid, scale)
                              for name, solid in solids.items()},
    }


def _polygon_mask(polygon, shape):
    image = Image.new("1", (shape[1], shape[0]))
    ImageDraw.Draw(image).polygon([tuple(p) for p in polygon], fill=1)
    return np.asarray(image, dtype=bool)


def print_mark_audit(frame, order, option):
    rows = []
    scale = order["mm_per_pixel"]
    for mark in order["print_marks"]:
        face_name = mark["face"]
        prism = option["solids"][face_name]
        source_mask = _polygon_mask(prism["source_polygon_px"], frame.shape)
        retained_polygon = option["front_polygons_px"][face_name]
        retained_mask = _polygon_mask(retained_polygon, frame.shape)
        target = np.asarray(mark["rgb"], dtype=int)
        matching = (np.abs(frame.rgb.astype(int) - target).max(axis=2)
                    <= mark["channel_tolerance"]) & source_mask
        x, y = mark["native_xy"]
        in_frame = 0 <= x < frame.shape[1] and 0 <= y < frame.shape[0]
        observed = frame.rgb[y, x].tolist() if in_frame else None
        claim_matches = (observed is not None and
                         all(abs(observed[c] - mark["rgb"][c]) <= mark["channel_tolerance"]
                             for c in range(3)))
        retained = int((matching & retained_mask).sum())
        rows.append({
            "face": face_name, "native_xy": mark["native_xy"], "claimed_rgb": mark["rgb"],
            "channel_tolerance": mark["channel_tolerance"],
            "observed_rgb_at_native_xy": observed, "native_pixel_supports_claim": bool(claim_matches),
            "matching_original_pixels": int(matching.sum()),
            "matching_pixels_retained": retained,
            "matching_pixels_removed": int(matching.sum()) - retained,
            "guaranteed_visible_on_adopted_solid": bool(retained > 0),
        })
    return rows


def plan_adoption(frame, order, vertical_relief_face=None):
    model, prisms = build_prisms(frame, order)
    names = [face.name for face in model["faces"]]
    base_face = order["base_face"]
    wall_names = [name for name in names if name != base_face]
    if len(wall_names) < 2:
        raise InputError("A trihedral corner adoption needs one base and two wall faces.")
    before = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            before.append({"first": names[i], "second": names[j],
                           "interpenetration_mm3": float(np.round(
                               overlap_volume(prisms[names[i]]["vertices"],
                                              prisms[names[j]]["vertices"]), 8))})
    hinge_cuts = hinge_reliefs(prisms, base_face, wall_names)
    options = {wall: corner_relief_option(prisms, wall_names, wall, order["mm_per_pixel"])
               for wall in wall_names}
    requested = vertical_relief_face or order.get("vertical_relief_face")
    if requested is None:
        requested = wall_names[0]
    if requested not in options:
        raise InputError("The vertical relief face must be one of the wall panels.")
    adopted = options[requested]
    extents = adopted["outer_extents_mm"]
    extent_check = None
    if order["required_outer_extents_mm"] is not None:
        required = np.asarray(order["required_outer_extents_mm"], dtype=float)
        delta = float(np.max(np.abs(extents - required)))
        extent_check = {
            "required_mm": required.tolist(), "adopted_mm": np.round(extents, 8).tolist(),
            "max_abs_deviation_mm": float(np.round(delta, 8)),
            "tolerance_mm": order["outer_fit_tolerance_mm"],
            "within_tolerance": bool(delta <= order["outer_fit_tolerance_mm"] + 1e-9),
        }
    removed_area = []
    for name in names:
        source = _polygon_mask(prisms[name]["source_polygon_px"], frame.shape)
        retained = _polygon_mask(adopted["front_polygons_px"][name], frame.shape)
        removed_pixels = int((source & ~retained).sum())
        removed_area.append({
            "face": name,
            "original_printed_pixels": int(source.sum()),
            "retained_printed_pixels": int((source & retained).sum()),
            "removed_printed_pixels": removed_pixels,
            "removed_printed_area_mm2": float(np.round(
                removed_pixels * order["mm_per_pixel"] ** 2, 8)),
            "floor_untouched": bool(name == base_face and removed_pixels == 0),
        })
    return {
        "model": model, "order": order, "wall_names": wall_names,
        "interpenetration_before_relief": before,
        "hinge_relief_cuts": [cut.record() for cut in hinge_cuts],
        "options": options, "adopted_face": requested, "adopted": adopted,
        "outer_extent_check": extent_check, "removed_stock": removed_area,
        "print_marks": print_mark_audit(frame, order, adopted),
    }


def plan_summary(plan):
    """JSON-safe summary used by every thick operation report."""
    order = plan["order"]
    adopted = plan["adopted"]
    return {
        "work_order_title": order["title"],
        "base_face": order["base_face"],
        "wall_faces": plan["wall_names"],
        "stock_thickness_mm": order["thickness_mm"],
        "mm_per_pixel": order["mm_per_pixel"],
        "vertical_relief_face": plan["adopted_face"],
        "hinge_relief_cuts": plan["hinge_relief_cuts"],
        "corner_cut": adopted["cut"].record(),
        "interpenetration_before_relief": plan["interpenetration_before_relief"],
        "residual_interpenetration_mm3": adopted["residual_interpenetration_mm3"],
        "outer_extent_check": plan["outer_extent_check"],
        "removed_stock": plan["removed_stock"],
        "front_polygons_px": {name: np.round(poly, 6).tolist()
                              for name, poly in adopted["front_polygons_px"].items()},
        "print_marks": plan["print_marks"],
        "cut_rule": "Planar through-cut normal to the trimmed printed face; full thickness kept behind every surviving original point.",
        "interior_angle_deg": order["interior_angle_deg"],
    }
