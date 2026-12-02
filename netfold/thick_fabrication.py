"""Millimetre cut guides and source-textured solid mesh for thick corner adoptions.

The SVG polygon coordinates and the OBJ prism vertices come from the same
adopted half-space geometry, so a downloaded cutting guide and the textured
solid cannot drift apart.  Front faces keep original photographic texture;
cut edge surfaces and plain backs carry the declared unprinted stock colour.
"""
from io import BytesIO
import json
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import numpy as np
from PIL import Image
from scipy.spatial import ConvexHull

from .thickstock import front_polygon_net, inverse_affine, plan_adoption
from .values import mapping


def _flat_net_polygons(plan):
    scale = plan["order"]["mm_per_pixel"]
    rows = []
    for name, prism in plan["adopted"]["solids"].items():
        # Retained printed polygon in millimetres on the original flat net.
        polygon_px = front_polygon_net(prism, scale)
        polygon_mm = polygon_px * scale
        source_mm = prism["source_polygon_px"] * scale
        rows.append({
            "face": name, "retained_mm": polygon_mm,
            "original_mm": source_mm, "retained_px": polygon_px,
            "thickness_mm": prism["thickness"],
        })
    return rows


def thick_cut_svg(frame, options):
    order = mapping(options["thick_corner_order"], "Thick corner work order")
    plan = plan_adoption(frame, order, options.get("vertical_relief_face"))
    scale = plan["order"]["mm_per_pixel"]
    width, height = frame.shape[1] * scale, frame.shape[0] * scale
    polygons = _flat_net_polygons(plan)
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.8g}mm" height="{height:.8g}mm" '
        f'viewBox="0 0 {width:.8g} {height:.8g}">',
        '<rect width="100%" height="100%" fill="white"/>',
        '<g fill="none" stroke="#c98a2e" stroke-width="0.25" stroke-dasharray="1.2 0.8">',
    ]
    for row in polygons:
        points = " ".join(f"{x:.8g},{y:.8g}" for x, y in row["original_mm"])
        lines.append(f'<polygon points="{points}"/>')
    lines.append('</g><g fill="none" stroke="#111" stroke-width="0.2">')
    for row in polygons:
        points = " ".join(f"{x:.8g},{y:.8g}" for x, y in row["retained_mm"])
        lines.append(f'<polygon points="{points}"/>')
    lines.append('</g><g fill="none" stroke="#a52c68" stroke-width="0.15" stroke-dasharray="1.5 1">')
    for hinge in plan["model"]["hinges"]:
        a, b = hinge["a"] * scale, hinge["b"] * scale
        lines.append(f'<path d="M{a[0]:.8g},{a[1]:.8g}L{b[0]:.8g},{b[1]:.8g}"/>')
    lines.append('</g><g font-family="sans-serif" font-size="2" fill="#222">')
    for row in polygons:
        centre = row["retained_mm"].mean(axis=0)
        lines.append(f'<text x="{centre[0]:.8g}" y="{centre[1]:.8g}">{escape(row["face"])}</text>')
    lines.append('</g></svg>')
    return "\n".join(lines).encode("utf-8")


def thick_mesh_package(frame, options):
    order = mapping(options["thick_corner_order"], "Thick corner work order")
    plan = plan_adoption(frame, order, options.get("vertical_relief_face"))
    scale = plan["order"]["mm_per_pixel"]
    obj = ["# NetFold thick card corner. Coordinates are millimetres.",
           "# Printed fronts reference the original photograph; edge and back faces are unprinted stock.",
           "mtllib corner.mtl"]
    texture_entries = []
    vertex_index = 1
    groups = []
    for name, prism in plan["adopted"]["solids"].items():
        vertices = prism["vertices"]
        start = vertex_index
        obj.append(f"g {name.replace(' ', '_')}_solid")
        for point in vertices:
            obj.append("v " + " ".join(f"{x:.10g}" for x in point))
        # Texture coordinates only for printed-front vertices.
        inverse, offset = inverse_affine(prism["matrix"])
        front_uv = {}
        for local, point in enumerate(vertices):
            flat = inverse @ point + offset
            if abs(flat[2]) < 1e-6:
                u = flat[0] / scale / (frame.shape[1] - 1)
                v = 1 - flat[1] / scale / (frame.shape[0] - 1)
                obj.append(f"vt {u:.10g} {v:.10g}")
                front_uv[local] = vertex_index + local
        groups.append((name, start, vertices, prism, front_uv))
        vertex_index += len(vertices)
    # Reopen groups for faces so vt indices are available.
    for name, start, vertices, prism, front_uv in groups:
        hull_vertices = prism["vertices"]
        hull = ConvexHull(hull_vertices)
        obj.append(f"g {name.replace(' ', '_')}_printed_front")
        obj.append("usemtl printed_front")
        for simplex in hull.simplices:
            world = hull_vertices[simplex]
            if max(abs((world[k] - prism["front"][0]) @ prism["normal"]) for k in range(3)) < 1e-7:
                global_ids = [start + i for i in simplex]
                obj.append("f " + " ".join(f"{i}/{i}" for i in global_ids))
        obj.append(f"g {name.replace(' ', '_')}_unprinted_stock")
        obj.append("usemtl unprinted_stock")
        for simplex in hull.simplices:
            world = hull_vertices[simplex]
            if max(abs((world[k] - prism["front"][0]) @ prism["normal"]) for k in range(3)) >= 1e-7:
                global_ids = [start + i for i in simplex]
                obj.append("f " + " ".join(str(i) for i in global_ids))
    image = BytesIO()
    Image.fromarray(frame.rgb).save(image, format="PNG")
    support = BytesIO()
    Image.fromarray(np.uint8(frame.valid) * 255).save(support, format="PNG")
    edge = order["returned_unprinted_edge_rgb"]
    record = {
        "units": "millimetres", "model": "finite_thickness_relieved_prisms",
        "stock_thickness_mm": order["thickness_mm"],
        "stock_direction": "behind the original printed front",
        "texture_source_sha256": frame.metadata.original_sha256,
        "cut_rule": "Planar through-cuts normal to the printed face; full thickness behind surviving points.",
        "adoption": _jsonable(plan),
        "unprinted_edge_rgb": edge,
        "limitations": [
            "Convex rigid prisms only",
            "Texture references the observed original raster on retained front faces",
            "No glue, fold order or hidden assembly inference",
        ],
    }
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        def add(name, raw):
            entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            archive.writestr(entry, raw)
        add("corner.obj", "\n".join(obj) + "\n")
        add("corner.mtl",
            "newmtl printed_front\nKd 1 1 1\nmap_Kd original-texture.png\n\n"
            f"newmtl unprinted_stock\nKd {edge[0]/255:.6f} {edge[1]/255:.6f} {edge[2]/255:.6f}\n")
        add("original-texture.png", image.getvalue())
        add("original-support.png", support.getvalue())
        add("cut-guide.svg", thick_cut_svg(frame, options))
        add("corner-adoption.json", json.dumps(record, ensure_ascii=False, indent=2))
    return output.getvalue()


def _jsonable(plan):
    return {
        "work_order_title": plan["order"]["title"],
        "base_face": plan["order"]["base_face"],
        "vertical_relief_face": plan["adopted_face"],
        "thickness_mm": plan["order"]["thickness_mm"],
        "mm_per_pixel": plan["order"]["mm_per_pixel"],
        "hinge_relief_cuts": plan["hinge_relief_cuts"],
        "corner_cut": plan["adopted"]["cut"].record(),
        "residual_interpenetration_mm3": plan["adopted"]["residual_interpenetration_mm3"],
        "outer_extent_check": plan["outer_extent_check"],
        "front_polygons_px": {name: np.round(poly, 6).tolist()
                              for name, poly in plan["adopted"]["front_polygons_px"].items()},
        "print_marks": plan["print_marks"],
        "removed_stock": plan["removed_stock"],
    }
