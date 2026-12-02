"""Fit a nonnegative map refill model with mixed zeros and continuous amounts."""

import numpy as np
from sklearn.linear_model import TweedieRegressor
from sklearn.metrics import mean_tweedie_deviance
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler

from src.domain.numeric import matrix, number


INPUTS = ("scheduled_walkers", "trail_open_hours", "carryover_maps", "event_day")
SEED = 201
PACKS_PER_BOX = 4


def predict(history, candidates, power):
    historical = matrix(history, INPUTS)
    cleaner = StandardScaler().fit(historical)
    model = TweedieRegressor(power=power, alpha=0.045, link="log", max_iter=500)
    model.fit(cleaner.transform(historical), [row["refill_packs"] for row in history])
    return model.predict(cleaner.transform(matrix(candidates, INPUTS)))


def split_holdout(rows):
    """Deterministic stratified zero/positive holdout shared by every model
    version comparison, so two versions are always scored on the same rows."""
    ordered = sorted(rows, key=lambda row: row["id"])
    history = [r for r in ordered if r["observed"]]
    pending = [r for r in ordered if not r["observed"]]
    has_refill = [int(r["refill_packs"] > 0) for r in history]
    if min(np.bincount(has_refill, minlength=2)) < 10:
        raise ValueError("Provide at least ten measured zeros and ten positive refill amounts.")
    if any(r["refill_packs"] > 0 for r in pending):
        raise ValueError("Unvisited map stops must use zero for refill_packs.")
    train, test = train_test_split(history, test_size=.25, random_state=SEED, stratify=has_refill)
    return ordered, history, pending, train, test


def evaluate(rows, params):
    ordered, history, pending, train, test = split_holdout(rows)
    holdout = predict(train, test, params.variance_power)
    actual = np.asarray([r["refill_packs"] for r in test])
    candidates = pending or test
    estimates = predict(history, pending, params.variance_power) if pending else holdout
    reference = matrix(history if pending else train, INPUTS)
    ranges = reference.min(axis=0), reference.max(axis=0)
    records = []
    for row, estimate, vector in zip(candidates, estimates, matrix(candidates, INPUTS)):
        recheck = bool(np.any((vector < ranges[0]) | (vector > ranges[1])))
        boxes = int(np.ceil(estimate / PACKS_PER_BOX)) if estimate >= 0.5 and row["trail_open_hours"] > 0 else 0
        records.append({
            "id": row["id"], "station": row["station"], "language": row["language"],
            "minutes_to_route": row["minutes_to_route"], "expected_refill_packs": number(estimate),
            "requested_boxes": boxes, "review": recheck,
        })
    baseline = np.full(len(test), np.mean([r["refill_packs"] for r in train]))
    return {
        "metrics": {"holdout_tweedie_deviance": number(mean_tweedie_deviance(actual, holdout, power=params.variance_power)),
                    "holdout_mean_baseline_deviance": number(mean_tweedie_deviance(actual, baseline, power=params.variance_power)),
                    "holdout_mae_packs": number(np.mean(np.abs(actual - holdout)))},
        "diagnostics": {"holdout_stops": len(test), "variance_power": params.variance_power,
                        "packs_per_box": PACKS_PER_BOX, "release_source": "pending" if pending else "held-out-replay"},
        "records": records,
    }
