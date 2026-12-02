"""Exercise the thick card corner workflow through the public HTTP endpoints."""
import json
import sys
import zipfile
from io import BytesIO
from urllib.request import Request, urlopen
from urllib.error import HTTPError

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080"


def call(method, route, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = Request(BASE + route, data=data, method=method,
                  headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=60) as response:
            raw = response.read()
            return response.status, raw
    except HTTPError as error:
        return error.code, error.read()


def j(route, body=None, method="POST"):
    status, raw = call(method, route, body)
    if status >= 400:
        raise AssertionError((method, route, status, raw[:400]))
    return json.loads(raw)


# 1. Card catalogue
cards = j("/api/corner-cards", method="GET")["cards"]
assert {c["card_file"] for c in cards} == {"corner-card.json", "acute-card.json"}
right = next(c for c in cards if c["card_file"] == "corner-card.json")
assert right["thickness_mm"] == {"floor": 0.6, "left": 0.6, "back": 0.6}
print("catalogue ok:", [c["title"] for c in cards])

# 2. Open right-angle corner survey
workspace = j("/api/workspaces/corner-demo", {"card_file": "corner-card.json"})
root = "/api/workspaces/" + workspace["id"]
overview = j(root, method="GET")
captures = overview["captures"]
assert len(captures) == 3, [c["measurement"]["name"] for c in captures]
net = next(c["id"] for c in captures if c["measurement"]["specimen_kind"] == "paper_net")
returns = [c["id"] for c in captures if c["measurement"]["specimen_kind"] == "folded_view"]
return_names = {c["id"]: c["measurement"]["name"] for c in captures}
assert len(returns) == 2
print("survey ok, captures:", [c["measurement"]["name"] for c in captures])

params = j("/api/corner-cards/corner-card.json/params", method="GET")
order = params["thick_corner_order"]

# 3. Adoption with default (left) relief
adopt = j(root + "/measure", {"operation": "corner-adoption", "captures": [net],
                               "params": {"thick_corner_order": order}, "save": True})
report = adopt["report"]
assert report["statistics"]["residual_interpenetration_mm3"] == 0.0
assert report["outer_extent_check"]["within_tolerance"] is True
assert report["statistics"]["guaranteed_print_marks"] == 1
assert report["statistics"]["lost_print_marks"] == 1
guaranteed = {m["face"] for m in report["guarantees"]["guaranteed_print_marks"]}
assert guaranteed == {"back"}, guaranteed
lost = {m["face"] for m in report["guarantees"]["print_marks_lost_to_relief"]}
assert lost == {"left"}, lost
assert report["guarantees"]["floor_panel_untouched"] is True
# Both relief options must be offered
option_faces = {o["vertical_relief_face"] for o in report["relief_options"]}
assert option_faces == {"left", "back"}
adopt_id = adopt["id"]
print("adoption (left relief) ok; guarantees back mark, loses left mark")

# 4. Reproducibility
replay = j("/api/results/" + adopt_id + "/reproduce", {})
assert replay["match"] is True, replay
print("reproduce ok")

# 5. Alternative relief (back)
adopt_b = j(root + "/measure", {"operation": "corner-adoption", "captures": [net],
                                 "params": {"thick_corner_order": order,
                                            "vertical_relief_face": "back"}, "save": True})
guaranteed_b = {m["face"] for m in adopt_b["report"]["guarantees"]["guaranteed_print_marks"]}
assert guaranteed_b == {"left"}, guaranteed_b
assert adopt_b["report"]["statistics"]["residual_interpenetration_mm3"] == 0.0
print("adoption (back relief) ok; guarantees left mark, loses back mark")

# 6. Trim guide, formed view, return checks.
#    Return 1 (left/blue mark visible) corresponds to the back-relief adoption;
#    return 2 (back/red mark visible) corresponds to the left-relief adoption.
guide = j(root + "/measure", {"operation": "corner-trim-guide", "captures": [net],
                               "params": {"thick_corner_order": order}, "save": True})
assert guide["report"]["removed_printed_pixels"] > 0
preview = j(root + "/measure", {"operation": "corner-formed-view", "captures": [net],
                                 "params": {"thick_corner_order": order}, "save": True})
assert preview["report"]["statistics"]["visible_pixels"] > 100000
assert preview["report"]["view"]["unprinted_edge_pixels"] > 0

def return_index(suffix):
    return next(cid for cid in returns if return_names[cid].endswith("return " + suffix))

pairing = [
    (return_index("1"), "back", "left"),    # return 1 shows the left/blue mark
    (return_index("2"), "left", "back"),    # return 2 shows the back/red mark
]
for return_id, relief_face, expected_mark_face in pairing:
    check = j(root + "/measure", {"operation": "corner-return-check",
                                   "captures": [net, return_id],
                                   "params": {"thick_corner_order": order,
                                              "vertical_relief_face": relief_face},
                                   "save": True})
    r = check["report"]
    assert r["silhouette"]["intersection_over_union"] == 1.0, r["silhouette"]
    assert r["silhouette"]["differing_pixels"] == 0
    matched = sorted(m["face"] for m in r["print_mark_checks"]
                     if m["return_shows_claimed_mark"])
    assert matched == [expected_mark_face], matched
    # Continuous cut-face projection vs the return's pixel-centre grey columns:
    # within two display pixels (independent rasterizer coverage rules).
    band = r["unprinted_edge_band"]
    projected = band["cut_face_projected_x_range"]
    grey = band["return_grey_column_range"]
    assert abs(min(projected) - grey[0]) <= 2.0 and abs(max(projected) - grey[1]) <= 2.0
    assert band["seam_projected_x"] == 260.0
    assert r["same_outline_other_edge_material"] is True
    print(f"return {return_id[:8]} with {relief_face}-relief: silhouette=1.0, "
          f"mark={expected_mark_face}, strip {projected} vs grey {grey}")

# Mismatched pair: left relief against return 1. The return still shows the
# left/blue mark, but this adoption removed that mark, so the report must expose
# the conflict instead of claiming the return matches the adopted solid.
mismatch = j(root + "/measure", {"operation": "corner-return-check",
                                  "captures": [net, return_index("1")],
                                  "params": {"thick_corner_order": order},
                                  "save": False})
assert mismatch["report"]["silhouette"]["intersection_over_union"] == 1.0
assert mismatch["report"]["same_outline_other_edge_material"] is True
left_row = next(m for m in mismatch["report"]["print_mark_checks"] if m["face"] == "left")
assert left_row["return_shows_claimed_mark"] is True
assert left_row["adoption_guarantees_mark"] is False
print("mismatched pair exposes return mark that the adopted relief removed")

# 7. Cross-adoption check: back-relief adoption matches return 1, left matches return 2
cross = j(root + "/measure", {"operation": "corner-return-check",
                               "captures": [net, return_index("1")],
                               "params": {"thick_corner_order": order,
                                          "vertical_relief_face": "back"}, "save": False})
matched = sorted(m["face"] for m in cross["report"]["print_mark_checks"]
                 if m["return_shows_claimed_mark"])
assert matched == ["left"], matched
print("cross adoption check ok: back relief matches return-01 left/blue mark")

# 8. Downloads: SVG and textured solid mesh ZIP
status, svg = call("GET", "/api/results/" + guide["id"] + "/cut-guide.svg")
assert status == 200 and svg[:4] == b"<svg" and b"mm" in svg
status, blob = call("GET", "/api/results/" + preview["id"] + "/paper-mesh.zip")
assert status == 200 and blob[:2] == b"PK"
archive = zipfile.ZipFile(BytesIO(blob))
assert set(archive.namelist()) == {"corner.obj", "corner.mtl", "original-texture.png",
                                    "original-support.png", "cut-guide.svg", "corner-adoption.json"}
record = json.loads(archive.read("corner-adoption.json"))
assert record["stock_thickness_mm"]["floor"] == 0.6
assert record["adoption"]["residual_interpenetration_mm3"] == 0.0
assert record["adoption"]["corner_cut"]["cut_edge_normal_to_printed_face"] is True
# SVG inside the zip matches its standalone download
assert archive.read("cut-guide.svg") == svg
print("downloads ok; mesh zip and SVG consistent")

# 9. Acute 60-degree order
acute_ws = j("/api/workspaces/corner-demo", {"card_file": "acute-card.json"})
acute_root = "/api/workspaces/" + acute_ws["id"]
acute_caps = j(acute_root, method="GET")["captures"]
acute_net = next(c["id"] for c in acute_caps if c["measurement"]["specimen_kind"] == "paper_net")
acute_order = j("/api/corner-cards/acute-card.json/params", method="GET")["thick_corner_order"]
acute = j(acute_root + "/measure", {"operation": "corner-adoption", "captures": [acute_net],
                                     "params": {"thick_corner_order": acute_order}, "save": True})
ar = acute["report"]
assert ar["statistics"]["residual_interpenetration_mm3"] == 0.0
assert ar["outer_extent_check"]["within_tolerance"] is True
assert abs(ar["outer_extent_check"]["adopted_mm"][2] - 15.58845727) < 1e-6
for cut in ar["adoption"]["hinge_relief_cuts"] + [ar["adoption"]["corner_cut"]]:
    assert cut["cut_edge_normal_to_printed_face"] is True
print("acute 60-degree adoption ok; extents", ar["outer_extent_check"]["adopted_mm"])

# 10. Reopening a saved result restores the exact adoption parameters
reopened = j("/api/results/" + adopt_id, method="GET")
assert reopened["report"]["adoption"]["stock_thickness_mm"]["left"] == 0.6
assert reopened["params"]["thick_corner_order"]["title"] == order["title"]
print("reopen ok; thickness and relief recovered from saved result")
print("\nALL THICK CORNER HTTP CHECKS PASSED")

