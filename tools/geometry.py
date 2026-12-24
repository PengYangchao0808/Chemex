from __future__ import annotations
import math
from collections.abc import Mapping, Sequence
from typing import Any


def _bbox_list(value: Any) -> list[float] | None:
    if value is None:
        return None
    try:
        seq = list(value)
    except Exception:
        return None
    if len(seq) != 4:
        return None
    try:
        nums = [float(v) for v in seq]
    except Exception:
        return None
    if not all(math.isfinite(v) for v in nums):
        return None
    if nums[2] <= nums[0] or nums[3] <= nums[1]:
        return None
    return nums


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else hi if value > hi else value


def _clamp_bbox(bbox: Sequence[float], xmax: float, ymax: float) -> list[float]:
    x0 = _clamp(float(bbox[0]), 0.0, xmax)
    y0 = _clamp(float(bbox[1]), 0.0, ymax)
    x1 = _clamp(float(bbox[2]), 0.0, xmax)
    y1 = _clamp(float(bbox[3]), 0.0, ymax)
    if x1 < x0: x0, x1 = x1, x0
    if y1 < y0: y0, y1 = y1, y0
    return [x0, y0, x1, y1]


def _crop_geometry(scheme: Mapping[str, Any], page_dims: tuple[float, float] | None, warnings: list[str]):
    """Return (crop_pts, crop_norm) in page TOPLEFT coordinates; fill missing side if possible."""
    pts = _bbox_list(scheme.get("bbox_pdf_points"))
    norm = _bbox_list(scheme.get("bbox_norm"))
    if pts is None and norm is not None and page_dims is not None:
        pw, ph = page_dims
        pts = [norm[0] * pw, norm[1] * ph, norm[2] * pw, norm[3] * ph]
    if norm is None and pts is not None and page_dims is not None:
        pw, ph = page_dims
        norm = [pts[0] / pw, pts[1] / ph, pts[2] / pw, pts[3] / ph]
    if norm is not None:
        norm = [_clamp(v, 0.0, 1.0) for v in norm]
        if norm[2] <= norm[0] or norm[3] <= norm[1]:
            warnings.append("scheme_bbox_norm_degenerate")
            norm = None
    if pts is not None and page_dims is not None:
        pw, ph = page_dims
        if pts[0] < 0 or pts[1] < 0 or pts[2] > pw + 1e-6 or pts[3] > ph + 1e-6:
            warnings.append("scheme_bbox_pdf_points_outside_page")
        pts = [_clamp(pts[0], 0.0, pw), _clamp(pts[1], 0.0, ph), _clamp(pts[2], 0.0, pw), _clamp(pts[3], 0.0, ph)]
    if pts is None and norm is None:
        warnings.append("scheme_crop_bbox_missing")
    return pts, norm


def _map_bbox(local_px: Sequence[float], width: float, height: float,
              crop_pts: Sequence[float] | None, crop_norm: Sequence[float] | None,
              page_dims: tuple[float, float] | None) -> dict[str, Any]:
    """Map a local pixel bbox (TOPLEFT) into page-level TOPLEFT norm + points."""
    local = _clamp_bbox(local_px, width, height)
    local_norm = [round(local[0] / width, 6), round(local[1] / height, 6),
                  round(local[2] / width, 6), round(local[3] / height, 6)]
    page_norm = None
    page_pts = None
    if crop_norm is not None:
        cx0, cy0, cx1, cy1 = (float(v) for v in crop_norm)
        page_norm = [round(_clamp(cx0 + local_norm[0] * (cx1 - cx0), 0.0, 1.0), 6),
                     round(_clamp(cy0 + local_norm[1] * (cy1 - cy0), 0.0, 1.0), 6),
                     round(_clamp(cx0 + local_norm[2] * (cx1 - cx0), 0.0, 1.0), 6),
                     round(_clamp(cy0 + local_norm[3] * (cy1 - cy0), 0.0, 1.0), 6)]
    if crop_pts is not None:
        px0, py0, px1, py1 = (float(v) for v in crop_pts)
        page_pts = [round(px0 + local_norm[0] * (px1 - px0), 4),
                    round(py0 + local_norm[1] * (py1 - py0), 4),
                    round(px0 + local_norm[2] * (px1 - px0), 4),
                    round(py0 + local_norm[3] * (py1 - py0), 4)]
        if page_dims is not None:
            pw, ph = page_dims
            page_pts = [_clamp(page_pts[0], 0.0, pw), _clamp(page_pts[1], 0.0, ph),
                        _clamp(page_pts[2], 0.0, pw), _clamp(page_pts[3], 0.0, ph)]
    if page_norm is None and page_pts is not None and page_dims is not None:
        pw, ph = page_dims
        page_norm = [round(_clamp(page_pts[0] / pw, 0.0, 1.0), 6), round(_clamp(page_pts[1] / ph, 0.0, 1.0), 6),
                     round(_clamp(page_pts[2] / pw, 0.0, 1.0), 6), round(_clamp(page_pts[3] / ph, 0.0, 1.0), 6)]
    if page_pts is None and page_norm is not None and page_dims is not None:
        pw, ph = page_dims
        page_pts = [round(page_norm[0] * pw, 4), round(page_norm[1] * ph, 4),
                    round(page_norm[2] * pw, 4), round(page_norm[3] * ph, 4)]
    return {"bbox": local, "bbox_local_px": list(local), "bbox_local_norm": local_norm,
            "bbox_norm": page_norm, "bbox_pdf_points": page_pts}


def assign_role_hints(bboxes: Sequence[Sequence[float] | None], image_size: tuple[float, float]) -> list[str]:
    """Provisional geometric role hint: reactant / product / reagent.

    This is NOT a chemistry classifier.  Small label-sized detections are
    ``reagent``; within a horizontal row (clustered by y-centre) the right-most
    large object is ``product`` and the rest are ``reactant``.  It is meant to
    seed a reviewer-facing candidate list, never to write payload directly.
    """
    width, height = float(image_size[0]), float(image_size[1])
    n = len(bboxes)
    hints = ["reactant"] * n
    valid = [(i, b) for i, b in enumerate(bboxes) if b is not None and len(b) == 4]
    if not valid:
        return hints
    areas = {i: max(0.0, (b[2] - b[0]) * (b[3] - b[1])) for i, b in valid}
    image_area = max(width * height, 1.0)
    # row clustering by y-centre, then left-to-right inside each row
    rows: list[list[tuple[int, Sequence[float]]]] = []
    for i, b in sorted(valid, key=lambda item: (item[1][1] + item[1][3]) / 2.0):
        cy = (b[1] + b[3]) / 2.0
        if rows:
            prev = rows[-1]
            prev_cy = sum((pb[1] + pb[3]) / 2.0 for _, pb in prev) / len(prev)
            if abs(cy - prev_cy) <= 0.22 * height:
                prev.append((i, b))
                continue
        rows.append([(i, b)])
    for row in rows:
        row.sort(key=lambda item: (item[1][0] + item[1][2]) / 2.0)
        for pos, (i, b) in enumerate(row):
            area_frac = areas[i] / image_area
            if area_frac < 0.012:
                hints[i] = "reagent"
            elif pos == len(row) - 1 and len(row) >= 2:
                hints[i] = "product"
            elif (b[0] + b[2]) / 2.0 >= 0.62 * width:
                hints[i] = "product"
            else:
                hints[i] = "reactant"
    return hints
