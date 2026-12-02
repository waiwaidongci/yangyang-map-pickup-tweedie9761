"""Synthetic usage in equivalent packs, including many zero-refill visits."""

import numpy as np


def sample_rows():
    rng = np.random.default_rng(407)
    rows = []
    for i in range(180):
        walkers = float(rng.integers(8, 175))
        hours = float(rng.integers(2, 13))
        carryover = float(rng.integers(1, 65))
        event = int(rng.random() < 0.28)
        mean = np.exp(0.03 + 0.010 * walkers + 0.073 * hours - 0.035 * carryover + 0.57 * event)
        rate = 1.8 * np.sqrt(mean)
        requests = int(rng.poisson(rate))
        used = float(rng.gamma(requests, mean / rate)) if requests else 0.0
        observed = i < 148
        if i in (148, 161):
            walkers = 235.0
        rows.append({
            "id": f"maps-{i + 1:03d}", "station": f"trailhead-{(i % 11) + 1}",
            "language": ("zh", "en", "large-print")[i % 3], "scheduled_walkers": walkers,
            "trail_open_hours": hours, "carryover_maps": carryover, "event_day": event,
            "minutes_to_route": int(rng.integers(8, 185)), "refill_packs": round(used, 2) if observed else 0.0,
            "observed": int(observed),
        })
    return rows
