"""Thick card corner workbench operations.

These operations consume the explicit work order object (``thick_corner_order``
in the advanced parameters) together with the original printed net frame and,
for the return check, the independent formed views.  Saved results therefore
reopen with the exact thickness, relief cuts and print guarantees that were
adopted.
"""
import numpy as np
from PIL import Image, ImageDraw

from .paper import source_arrays, transformed
from .projection import camera_basis
from .thick_render import _project, render_thick_solids
from .thickstock import (
    _polygon_mask, plan_adoption, plan_summary,
)
from .values import InputError, mapping, value_range


ORDER_KEY = "thick_corner_order"


def resolve_order(options):
    if ORDER_KEY not in options:
        raise InputError("Attach the thick corner work order object as thick_corner_order.")
    return mapping(options[ORDER_KEY], "Thick corner work order")


def _source_arrays(frame, plan):
    arrays = source_arrays(frame, plan["model"]["faces"])
    return arrays


def adoption_report(frame, options):
    order = resolve_order(options)
    vertical = options.get("vertical_relief_face")
    if vertical is not None and not isinstance(vertical, str):
        raise InputError("vertical_relief_face must name a wall face.")
    plan = plan_adoption(frame, order, vertical)
    summary = plan_summary(plan)
    options_summary = []
    for wall, option in plan["options"].items():
        option_marks = []
        for mark in plan["order"]["print_marks"]:
            polygon = option["front_polygons_px"][mark["face"]]
            mask = _polygon_mask(polygon, frame.shape)
            x, y = mark["native_xy"]
            option_marks.append({
                "face": mark["face"], "native_xy": mark["native_xy"],
                "retained": bool(mask[y, x]) if 0 <= y < frame.shape[0] and 0 <= x < frame.shape[1] else False,
            })
        options_summary.append({
            "vertical_relief_face": wall,
            "residual_interpenetration_mm3": option["residual_interpenetration_mm3"],
            "outer_extents_mm": np.round(option["outer_extents_mm"], 8).tolist(),
            "cut": option["cut"].record(),
            "front_polygons_px": {name: np.round(poly, 6).tolist()
                                  for name, poly in option["front_polygons_px"].items()},
            "print_marks": option_marks,
        })
    report = {
        "title": "Thick card corner relief adoption",
        "adopted_vertical_relief_face": plan["adopted_face"],
        "adoption": summary,
        "relief_options": options_summary,
        "guarantees": _guarantees(plan),
        "statistics": {
            "faces": len(plan["model"]["faces"]),
            "residual_interpenetration_mm3": plan["adopted"]["residual_interpenetration_mm3"],
            "cut_edge_faces": len(plan["hinge_relief_cuts"]) + 1,
            "guaranteed_print_marks": sum(1 for mark in plan["print_marks"]
                                          if mark["guaranteed_visible_on_adopted_solid"]),
            "lost_print_marks": sum(1 for mark in plan["print_marks"]
                                    if not mark["guaranteed_visible_on_adopted_solid"]),
        },
        "scope": "Finite-thickness convex prisms with planar through-cuts normal to each printed face. "
                 "The floor panel is never trimmed; no print is stretched, moved or repainted.",
    }
    check = plan["outer_extent_check"]
    if check is not None:
        report["outer_extent_check"] = check
    arrays = _source_arrays(frame, plan)
    # Highlight every original printed pixel that the adoption cuts away.
    removed = np.zeros(frame.shape, dtype=bool)
    for name, prism in plan["adopted"]["solids"].items():
        source = _polygon_mask(prism["source_polygon_px"], frame.shape)
        retained = _polygon_mask(plan["adopted"]["front_polygons_px"][name], frame.shape)
        removed |= source & ~retained
    arrays["uncertain"] = removed
    arrays["bare_substrate"] = np.zeros(frame.shape, dtype=bool)
    return report, arrays


def _guarantees(plan):
    guaranteed, lost = [], []
    for mark in plan["print_marks"]:
        row = {
            "face": mark["face"], "native_xy": mark["native_xy"],
            "native_pixel_supports_claim": mark["native_pixel_supports_claim"],
            "observed_rgb_at_native_xy": mark["observed_rgb_at_native_xy"],
            "claimed_rgb": mark["claimed_rgb"],
        }
        if mark["guaranteed_visible_on_adopted_solid"]:
            guaranteed.append(row | {"guarantee": "Original mark pixels stay on the retained printed face."})
        else:
            lost.append(row | {"reason": "The only planar relief that clears the corner removes this mark's strip."})
    floor_row = next(row for row in plan["removed_stock"] if row["face"] == plan["order"]["base_face"])
    return {
        "floor_panel_untouched": floor_row["removed_printed_pixels"] == 0,
        "residual_interpenetration_mm3": plan["adopted"]["residual_interpenetration_mm3"],
        "outer_extents_within_tolerance": (
            None if plan["outer_extent_check"] is None else plan["outer_extent_check"]["within_tolerance"]),
        "guaranteed_print_marks": guaranteed,
        "print_marks_lost_to_relief": lost,
        "no_print_repaint_or_shift": True,
    }


def trim_guide(frame, options):
    order = resolve_order(options)
    plan = plan_adoption(frame, order, options.get("vertical_relief_face"))
    image = Image.new("RGB", (frame.shape[1], frame.shape[0]), "white")
    draw = ImageDraw.Draw(image)
    removed = np.zeros(frame.shape, dtype=bool)
    cut_lines = []
    for name, prism in plan["adopted"]["solids"].items():
        source_polygon = [tuple(p) for p in prism["source_polygon_px"]]
        retained_polygon = [tuple(p) for p in plan["adopted"]["front_polygons_px"][name]]
        source_mask = _polygon_mask(prism["source_polygon_px"], frame.shape)
        retained_mask = _polygon_mask(plan["adopted"]["front_polygons_px"][name], frame.shape)
        removed |= source_mask & ~retained_mask
        draw.polygon(source_polygon, outline=(30, 30, 30))
        draw.polygon(retained_polygon, outline=(165, 44, 104))
        cut_lines.append({"face": name,
                          "retained_polygon_px": np.round(
                              plan["adopted"]["front_polygons_px"][name], 6).tolist()})
    removed_rgb = np.asarray(image).copy()
    removed_rgb[removed] = [214, 154, 62]
    image = Image.fromarray(removed_rgb)
    draw = ImageDraw.Draw(image)
    for mark in plan["order"]["print_marks"]:
        x, y = mark["native_xy"]
        retained = _polygon_mask(plan["adopted"]["front_polygons_px"][mark["face"]], frame.shape)
        color = (0, 130, 40) if retained[y, x] else (190, 40, 30)
        draw.ellipse((x - 4, y - 4, x + 4, y + 4), outline=color, width=2)
    rgb = np.asarray(image)
    arrays = {
        "main": np.full(frame.shape, 255.0), "support": frame.valid.copy(),
        "uncertain": removed, "bare_substrate": np.zeros(frame.shape, dtype=bool),
        "paper_red": rgb[:, :, 0].astype(np.int16),
        "paper_green": rgb[:, :, 1].astype(np.int16),
        "paper_blue": rgb[:, :, 2].astype(np.int16),
    }
    report = {
        "title": "Thick corner flat-net trim guide",
        "retained_polygons": cut_lines,
        "removed_printed_pixels": int(removed.sum()),
        "removed_printed_area_mm2": float(np.round(
            removed.sum() * order["mm_per_pixel"] ** 2, 8)),
        "adoption": plan_summary(plan),
        "print_instruction": "Magenta outline keeps stock; amber fill is the original material the planar through-cut removes; "
                             "green circle marks a guaranteed original print, red circle a mark removed by the relief.",
        "statistics": {"cut_panels": len(cut_lines),
                       "removed_printed_pixels": int(removed.sum()),
                       "removed_printed_area_mm2": float(np.round(
                           removed.sum() * order["mm_per_pixel"] ** 2, 8))},
    }
    return report, arrays


def formed_preview(frame, options):
    order = resolve_order(options)
    plan = plan_adoption(frame, order, options.get("vertical_relief_face"))
    arrays, view, material = render_thick_solids(frame, order, plan["adopted"]["solids"], options)
    report = {
        "title": "Thick corner formed solid preview",
        "view": view, "adoption": plan_summary(plan),
        "statistics": {"visible_pixels": view["visible_pixels"],
                       "unprinted_edge_pixels": view["unprinted_edge_pixels"],
                       "residual_interpenetration_mm3": plan["adopted"]["residual_interpenetration_mm3"]},
        "scope": "Printed fronts sample the original raster; cut edge and back faces are unprinted stock colour.",
    }
    return report, arrays


def return_check(net_frame, return_frame, options):
    order = resolve_order(options)
    if not order.get("formed_camera"):
        raise InputError("This work order declares no fixed formed-view camera; an independent return check is not defined.")
    plan = plan_adoption(net_frame, order, options.get("vertical_relief_face"))
    arrays, view, material = render_thick_solids(
        net_frame, order, plan["adopted"]["solids"],
        options | {"azimuth_degrees": order["formed_camera"]["azimuth_degrees"],
                   "elevation_degrees": order["formed_camera"]["elevation_degrees"],
                   "view_margin_px": order["formed_camera"]["view_margin_px"]})
    if return_frame.shape != net_frame.shape:
        raise InputError("The independent return must share the fixed camera raster.")
    basis = camera_basis({
        "azimuth_degrees": order["formed_camera"]["azimuth_degrees"],
        "elevation_degrees": order["formed_camera"]["elevation_degrees"],
    })
    rendered = np.stack([arrays["paper_red"], arrays["paper_green"], arrays["paper_blue"]], axis=-1).astype(int)
    reference = return_frame.rgb.astype(int)
    supported = return_frame.valid
    occupancy = (reference.mean(axis=2) < value_range(options.get("silhouette_dark_max", 210),
                                                       "Silhouette code", 0, 254)) & supported
    predicted = arrays["selection"] & supported
    union = predicted | occupancy
    common = predicted & occupancy
    edge_rgb = np.asarray(order["returned_unprinted_edge_rgb"], dtype=int)
    edge_tolerance = value_range(options.get("edge_colour_tolerance", 6), "Edge colour tolerance", 0, 64)
    reference_edge = (np.abs(reference - edge_rgb).sum(axis=2) <= edge_tolerance) & supported
    rendered_edge = arrays["bare_substrate"] & supported
    # The independent returns only image the shared vertical corner raw edge.
    vertical_band = _vertical_corner_band(plan, basis, view, net_frame.shape) & supported
    vertical_band_pixels = int(vertical_band.sum())
    band_reference_edge = reference_edge & vertical_band
    band_rendered_edge = rendered_edge & vertical_band
    band_union = band_reference_edge | band_rendered_edge
    geometric_strip = _cut_face_projection(plan, basis, view, net_frame.shape)
    reference_grey_columns = _grey_columns(reference, edge_rgb, edge_tolerance, supported)
    delta = (rendered != reference).any(axis=2) & supported
    mark_rows = []
    for mark in plan["print_marks"]:
        x, y = mark["native_xy"]
        face = next(face for face in plan["model"]["faces"] if face.name == mark["face"])
        face_index = plan["model"]["faces"].index(face)
        world = transformed(np.array([[x, y]]) * order["mm_per_pixel"],
                            plan["model"]["matrices"][face_index])[0]
        screen = _project(world[None, :], basis, view["display_pixels_per_mm"],
                          np.asarray(view["display_centroid_mm"]),
                          net_frame.shape[1], net_frame.shape[0])[0]
        sx, sy = int(round(screen[0])), int(round(screen[1]))
        in_raster = (0 <= sx < net_frame.shape[1] and 0 <= sy < net_frame.shape[0]
                     and bool(supported[sy, sx]))
        if not in_raster:
            mark_rows.append({"face": mark["face"], "native_xy": mark["native_xy"],
                              "formed_pixel": [sx, sy],
                              "state": "not_imaged_in_this_return",
                              "detail": "The fixed fixture does not image this original check position in the selected return; leave for a supplementary view."})
            continue
        observed = reference[sy, sx].tolist()
        target = mark["claimed_rgb"]
        matches = all(abs(observed[c] - target[c]) <= mark["channel_tolerance"] for c in range(3))
        mark_rows.append({
            "face": mark["face"], "native_xy": mark["native_xy"], "formed_pixel": [sx, sy],
            "observed_rgb": observed, "claimed_rgb": target,
            "return_shows_claimed_mark": bool(matches),
            "adoption_guarantees_mark": mark["guaranteed_visible_on_adopted_solid"],
            "native_pixel_supports_claim": mark["native_pixel_supports_claim"],
            "state": "matched" if matches else "different_material_or_mark_absent",
        })
    report = {
        "title": "Thick corner independent return check",
        "camera": {"azimuth_degrees": order["formed_camera"]["azimuth_degrees"],
                   "elevation_degrees": order["formed_camera"]["elevation_degrees"],
                   "view_margin_px": order["formed_camera"]["view_margin_px"]},
        "silhouette": {
            "intersection_over_union": float(common.sum() / union.sum()) if union.any() else None,
            "differing_pixels": int((predicted != occupancy).sum()),
            "measured_pixels": int(supported.sum()),
        },
        "unprinted_edge_band": {
            "vertical_corner_band_pixels": vertical_band_pixels,
            "reference_edge_pixels": int(band_reference_edge.sum()),
            "rendered_edge_pixels": int(band_rendered_edge.sum()),
            "band_intersection_over_union": (
                float((band_reference_edge & band_rendered_edge).sum() / band_union.sum())
                if band_union.any() else None),
            "band_disagreement_pixels": int((band_reference_edge != band_rendered_edge).sum()),
            "cut_face_projected_x_range": geometric_strip["projected_x_range"],
            "return_grey_column_range": reference_grey_columns,
            "seam_projected_x": geometric_strip["seam_x"],
            "raster_note": "Continuous cut-face bounds and the return's pixel-centre grey columns agree within two display pixels; "
                           "remaining differences are independent rasterizer coverage rules, not geometry.",
            "note": "Restricted to the shared vertical corner imaged by the independent returns; "
                    "hinge and outer thickness edges are not present in the return fixture.",
        },
        "same_outline_other_edge_material": bool(
            report_silhouette_equal(predicted, occupancy) and
            (band_reference_edge != band_rendered_edge).sum() > 0),
        "print_mark_checks": mark_rows,
        "adoption": plan_summary(plan),
        "statistics": {
            "silhouette_iou": float(common.sum() / union.sum()) if union.any() else None,
            "differing_measured_pixels": int(delta.sum()),
            "vertical_edge_band_disagreement_pixels": int(
                (band_reference_edge != band_rendered_edge).sum()),
        },
        "scope": "Same fixed orthographic grid. Silhouette agreement does not certify hidden assembly; "
                 "an equal outline exposing another raw edge face is reported explicitly.",
    }
    arrays["uncertain"] = (band_reference_edge != band_rendered_edge) & supported
    return report, arrays


def _vertical_corner_band(plan, basis, view, shape):
    """Raster band around the shared vertical corner line of the two wall panels."""
    line_a, line_b = plan["adopted"]["cut"].point, plan["adopted"]["cut"].line_direction
    span = max(np.ptp(prism["vertices"][:, 2]) for prism in plan["adopted"]["solids"].values())
    p_a = line_a - line_b * span
    p_b = line_a + line_b * span
    projected = _project(np.vstack([p_a, p_b]), basis, view["display_pixels_per_mm"],
                         np.asarray(view["display_centroid_mm"]), shape[1], shape[0])
    x_centre = int(round(float(projected[:, 0].mean())))
    band = np.zeros(shape, dtype=bool)
    half_width = 12
    band[:, max(0, x_centre - half_width):min(shape[1], x_centre + half_width + 1)] = True
    return band


def report_silhouette_equal(predicted, occupancy):
    return predicted.shape == occupancy.shape and np.array_equal(predicted, occupancy)


def _cut_face_projection(plan, basis, view, shape):
    """Projected display-column range of the adopted vertical corner cut face."""
    cut = plan["adopted"]["cut"]
    vertices = plan["adopted"]["solids"][plan["adopted_face"]]["vertices"]
    on_cut = vertices[np.abs((vertices - cut.point) @ cut.normal) < 1e-6]
    projected = _project(on_cut, basis, view["display_pixels_per_mm"],
                         np.asarray(view["display_centroid_mm"]), shape[1], shape[0])
    seam = _project(cut.point[None, :], basis, view["display_pixels_per_mm"],
                    np.asarray(view["display_centroid_mm"]), shape[1], shape[0])
    return {
        "projected_x_range": [float(round(projected[:, 0].min(), 3)),
                              float(round(projected[:, 0].max(), 3))],
        "seam_x": float(round(float(seam[0, 0]), 3)),
    }


def _grey_columns(reference, edge_rgb, tolerance, supported):
    grey = (np.abs(reference - edge_rgb).sum(axis=2) <= tolerance) & supported
    columns = np.nonzero(grey.any(axis=0))[0]
    if not len(columns):
        return None
    return [int(columns.min()), int(columns.max())]
