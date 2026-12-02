"""Assign packed print boxes to the next stops without exceeding dispatch stock."""

from collections import Counter


def plan(records, capacity: int) -> dict:
    candidates = sorted(
        (r for r in records if not r["review"] and r["requested_boxes"] > 0),
        key=lambda r: (r["minutes_to_route"], -r["expected_refill_packs"], r["id"]),
    )
    remaining = capacity
    items, unfilled = [], []
    boxes_by_language = Counter()
    for row in candidates:
        packed = min(remaining, row["requested_boxes"])
        if packed:
            items.append({**row, "loaded_boxes": packed})
            boxes_by_language[row["language"]] += packed
            remaining -= packed
        if packed < row["requested_boxes"]:
            unfilled.append({"id": row["id"], "unfilled_boxes": row["requested_boxes"] - packed})
    return {
        "capacity_unit": "trail_map_shuttle_boxes",
        "items": items,
        "boxes_loaded": capacity - remaining,
        "boxes_remaining": remaining,
        "boxes_by_language": dict(sorted(boxes_by_language.items())),
        "unfilled_stops": unfilled,
        "count_before_loading_ids": sorted(r["id"] for r in records if r["review"]),
    }
