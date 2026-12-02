"""Explicit thick-corner work order samples and their ready-made survey data.

The cards, original prints, support masks, formed views and fixed camera fixture
under ``data/corner-inputs`` are declared program samples, not user uploads.  A
survey created from one of them stores every original frame through the normal
capture pipeline, while the full work order travels inside each saved thick
operation so a reopened result can recover the exact thickness, relief and
print guarantees.
"""
from datetime import datetime, timezone
from pathlib import Path

from .frame import from_upload
from .thickstock import normalize_work_order
from .values import InputError, mapping, sequence


CORNER_DATA = Path(__file__).resolve().parent.parent / "data" / "corner-inputs"
CORNER_CARDS = ("corner-card.json", "acute-card.json")
STAMP = datetime(2026, 12, 2, tzinfo=timezone.utc).isoformat()


def list_cards(data_root=None):
    root = Path(data_root) / "corner-inputs" if data_root else CORNER_DATA
    cards = []
    for filename in CORNER_CARDS:
        path = root / filename
        if path.exists():
            order = normalize_work_order(_read_json(path))
            cards.append({"card_file": filename, "title": order["title"],
                          "base_face": order["base_face"],
                          "thickness_mm": order["thickness_mm"],
                          "has_formed_views": bool(order["formed_views"]),
                          "interior_angle_deg": order["interior_angle_deg"]})
    return cards


def _read_json(path):
    import json
    with open(path, "rb") as stream:
        return mapping(json.loads(stream.read().decode("utf-8")), "Corner card file")


def load_card(card_file, data_root=None):
    root = Path(data_root) / "corner-inputs" if data_root else CORNER_DATA
    if card_file not in CORNER_CARDS or not (root / card_file).exists():
        raise InputError("Choose one of the declared corner work order samples.")
    return normalize_work_order(_read_json(root / card_file)), root


def _frame(root, filename, metadata, support_file=None):
    photo = (root / filename).read_bytes()
    support = (root / support_file).read_bytes() if support_file else None
    source_name = filename
    support_name = support_file
    return from_upload(photo, metadata, support, source_name=source_name,
                       support_name=support_name, synthetic=True)


def corner_frames(order, root):
    """Build the original net frame and every independent formed view frame."""
    raw = order["fold_options"]
    base_meta = {
        "captured_at": STAMP, "mm_per_pixel": order["mm_per_pixel"],
        "orientation": "upright", "light_mode": "reflected",
        "specimen_kind": "paper_net", "specimen_part": "front",
        "instrument": "Fixed orthographic teaching fixture",
        "notes": "Declared thick-corner work order original print; stock thickness extends behind this face.",
        "name": f"{order['title']} · Original printed net",
    }
    # Recover source file names from the original card payload.
    source_card = _read_json(root / _card_filename(order, root))
    frames = [_frame(root, source_card["original"], base_meta, source_card.get("support"))]
    camera = order.get("formed_camera") or {}
    for index, view_name in enumerate(order["formed_views"], start=1):
        support_name = source_card.get("formed_support")
        meta = {
            "captured_at": STAMP, "mm_per_pixel": order["mm_per_pixel"],
            "orientation": "upright", "light_mode": "reflected",
            "specimen_kind": "folded_view", "specimen_part": "formed",
            "instrument": "Fixed orthographic teaching fixture",
            "notes": f"Independent simulated assembly return {index}; "
                     f"azimuth {camera.get('azimuth_degrees')} deg, elevation {camera.get('elevation_degrees')} deg.",
            "name": f"{order['title']} · Independent formed return {index}",
        }
        frames.append(_frame(root, view_name, meta, support_name))
    return frames


def _card_filename(order, root):
    for filename in CORNER_CARDS:
        path = root / filename
        if path.exists():
            candidate = normalize_work_order(_read_json(path))
            if candidate["title"] == order["title"]:
                return filename
    raise InputError("The corner work order source card is no longer available.")


def order_payload(order):
    """Compact JSON-safe copy stored verbatim in every thick operation params."""
    return {
        "thick_corner_order": order,
        "vertical_relief_face": order.get("vertical_relief_face"),
    }
