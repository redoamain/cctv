"""Geometry helpers for checking whether a detected person enters the ROI zone."""

from __future__ import annotations

from typing import Iterable, Sequence

Point = tuple[float, float]
Polygon = Sequence[Sequence[float]]


def point_in_polygon(x: float, y: float, polygon: Polygon) -> bool:
    """Ray-casting check for whether normalized point (x, y) lies inside polygon."""
    if len(polygon) < 3:
        return False

    inside = False
    n = len(polygon)
    px1, py1 = float(polygon[0][0]), float(polygon[0][1])

    for i in range(1, n + 1):
        px2, py2 = float(polygon[i % n][0]), float(polygon[i % n][1])
        if min(py1, py2) < y <= max(py1, py2) and x <= max(px1, px2):
            if py1 != py2:
                x_intersect = (y - py1) * (px2 - px1) / (py2 - py1) + px1
            else:
                x_intersect = px1
            if px1 == px2 or x <= x_intersect:
                inside = not inside
        px1, py1 = px2, py2

    return inside


def box_enters_zone(
    box: Sequence[float],
    polygon: Polygon,
    zone_enabled: bool,
) -> bool:
    """Return True if a normalized [x1, y1, x2, y2] person box triggers the zone.

    Checks the bottom-center (feet position) and center of the bounding box so
    a person standing on the zone boundary is reliably detected.
    """
    if not zone_enabled or len(polygon) < 3:
        return True

    x1, y1, x2, y2 = (float(v) for v in box)
    cx = (x1 + x2) / 2.0
    cy = (y1 + y2) / 2.0
    foot_y = y2 - (y2 - y1) * 0.08  # slightly above bottom edge for natural floor contact

    return point_in_polygon(cx, foot_y, polygon) or point_in_polygon(cx, cy, polygon)


def filter_intruding_boxes(
    boxes: Iterable[dict],
    polygon: Polygon,
    zone_enabled: bool,
) -> list[dict]:
    """Annotate each detection dict with `in_zone` and return those inside the zone."""
    intruding: list[dict] = []
    for item in boxes:
        in_zone = box_enters_zone(item["box"], polygon, zone_enabled)
        item["in_zone"] = in_zone
        if in_zone:
            intruding.append(item)
    return intruding
