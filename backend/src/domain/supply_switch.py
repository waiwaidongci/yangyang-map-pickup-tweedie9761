"""补给模型换版的纯领域规则。

两条业务要求在这里落地：

1. 两个模型版本必须在**同一批留出记录**上，用项目现有的 Tweedie 偏差
   （``holdout_tweedie_deviance``）比较；划分种子、分层和比例与
   :mod:`src.domain.algorithm` 完全一致，因此两次评估看到的留出记录逐行相同。

2. 断供站的真实需求只被盘点给出的上下界 ``[lower, upper]`` 约束，而当场需求
   总数 ``total`` 是确定的。把总数分摊到各站得到分摊向量 ``x``，可行分摊集合为
   ``L_i <= x_i <= U_i`` 且 ``sum(x) = total`` 的多面体。换版门槛是：
   - 存在可行分摊（``sum(L) <= total <= sum(U)``）；
   - 新版模型在**每一种**可行分摊下的偏差都不高，即该多面体上的最差
     Tweedie 偏差不超过既有门槛（``decision.RULE["threshold"] == 4.8``）。

Tweedie 偏差对真实值 ``y``（固定预测）在 power∈(1,2) 时是凸函数，凸函数在
紧多面体上的最大值必在某个顶点取得，所以枚举全部顶点即可得到精确的最差偏差，
无需采样或近似。
"""

import math
from itertools import product

import numpy as np
from sklearn.metrics import mean_tweedie_deviance

from src.domain import algorithm, decision
from src.domain.numeric import number

#: 换版门槛复用审核门槛：偏差 “不高” 即不超过既有 4.8。
THRESHOLD = decision.RULE["threshold"]
METRIC = decision.RULE["metric"]

SWITCH_RULE = {
    "metric": "robust_" + METRIC,
    "operator": "<=",
    "threshold": THRESHOLD,
    "condition": "feasible_allocation_and_worst_case_deviance_at_most_threshold",
}


class AllocationError(ValueError):
    """分摊输入不合法（边界倒置、长度不一致等）。"""


def _as_bounds(items):
    """Normalize inventory items into aligned key/lower/upper arrays."""
    keys, lower, upper = [], [], []
    for index, item in enumerate(items):
        if isinstance(item, dict):
            key = str(item.get("stop_id", item.get("id", f"stop-{index}")))
            lo = item.get("demand_lower", item.get("lower"))
            hi = item.get("demand_upper", item.get("upper"))
        else:  # pragma: no cover - defensive for tuple/list callers
            key = str(item[0])
            lo, hi = item[1], item[2]
        lo = float(lo)
        hi = float(hi)
        if not (math.isfinite(lo) and math.isfinite(hi)):
            raise AllocationError("Demand bounds must be finite numbers.")
        if lo < 0 or hi < 0:
            raise AllocationError("Demand bounds must be non-negative.")
        if hi < lo:
            raise AllocationError(f"Demand upper bound is below lower bound for {key!r}.")
        keys.append(key)
        lower.append(lo)
        upper.append(hi)
    if not keys:
        raise AllocationError("At least one stockout station is required.")
    return keys, np.asarray(lower, dtype=float), np.asarray(upper, dtype=float)


def feasibility(lower, upper, total):
    """Return the feasibility facts for the bounded apportionment polytope."""
    lower = np.asarray(lower, dtype=float)
    upper = np.asarray(upper, dtype=float)
    total = float(total)
    lower_sum = float(lower.sum())
    upper_sum = float(upper.sum())
    feasible = (
        math.isfinite(total)
        and total >= 0
        and bool(np.all(lower >= 0) and np.all(upper >= lower))
        and lower_sum - 1e-9 <= total <= upper_sum + 1e-9
    )
    return {
        "feasible": feasible,
        "total_demand": number(total),
        "lower_sum": number(lower_sum),
        "upper_sum": number(upper_sum),
        "slack_below": number(max(0.0, total - lower_sum)),
        "slack_above": number(max(0.0, upper_sum - total)),
    }


def proportional_allocation(lower, upper, total):
    """Deterministic balanced apportionment: fill every bound interval by the
    same global fraction of the available headroom.

    This is a canonical *reporting* allocation; the switch gate itself considers
    the whole feasible polytope.
    """
    lower = np.asarray(lower, dtype=float)
    upper = np.asarray(upper, dtype=float)
    total = float(total)
    headroom = float((upper - lower).sum())
    if headroom <= 1e-12:
        if abs(total - float(lower.sum())) > 1e-9:
            raise AllocationError("Bounds are tight but the total demand does not match.")
        return lower.copy()
    fraction = (total - float(lower.sum())) / headroom
    fraction = min(1.0, max(0.0, fraction))
    return lower + fraction * (upper - lower)


def polytope_vertices(lower, upper, total):
    """All vertices of ``{L <= x <= U, sum(x) = total}``.

    A vertex has all but at most one coordinate pinned to a bound. For each
    choice of the free coordinate ``k``, every other coordinate is either its
    lower or upper bound; ``x_k`` is then fixed by the total and must lie in
    its interval.
    """
    lower = np.asarray(lower, dtype=float)
    upper = np.asarray(upper, dtype=float)
    n = len(lower)
    total = float(total)
    vertices = set()
    for free in range(n):
        others = [j for j in range(n) if j != free]
        for bits in product((0, 1), repeat=n - 1):
            point = np.empty(n, dtype=float)
            fixed_sum = 0.0
            for j, use_upper in zip(others, bits):
                value = upper[j] if use_upper else lower[j]
                point[j] = value
                fixed_sum += value
            free_value = total - fixed_sum
            if lower[free] - 1e-9 <= free_value <= upper[free] + 1e-9:
                point[free] = min(upper[free], max(lower[free], free_value))
                vertices.add(tuple(round(float(v), 9) for v in point))
    return [np.asarray(v, dtype=float) for v in sorted(vertices)]


def _deviance(actual, predicted, power):
    """The project's existing deviation metric, with non-finite results."""
    try:
        value = float(mean_tweedie_deviance(
            np.asarray(actual, dtype=float),
            np.asarray(predicted, dtype=float),
            power=power,
        ))
    except (ValueError, FloatingPointError):
        return math.inf
    return value if math.isfinite(value) else math.inf


def robust_allocation_gate(items, total_demand, predictions, power=1.5,
                            threshold=THRESHOLD):
    """Evaluate the switch gate over every feasible allocation.

    Parameters
    ----------
    items:
        Inventory rows, each ``{"stop_id", "demand_lower", "demand_upper"}``
        (keys ``lower``/``upper`` are accepted as aliases).
    total_demand:
        The scene-wide total demand that must be apportioned.
    predictions:
        Either a mapping ``stop_id -> predicted packs`` or a sequence aligned
        with ``items``. These are the new model's per-stop estimates.
    power:
        Tweedie variance power used by the new version (the same parameter the
        existing holdout metric uses).
    threshold:
        “偏差不高” 的上限，默认复用审核门槛 4.8。

    Returns
    -------
    dict with feasibility, the canonical allocation, the worst-case deviation
    over all feasible allocations and the final ``allowed`` flag.
    """
    keys, lower, upper = _as_bounds(items)
    if isinstance(predictions, dict):
        try:
            pred = np.asarray([float(predictions[k]) for k in keys], dtype=float)
        except KeyError as missing:
            raise AllocationError(f"Missing model prediction for stop {missing.args[0]!r}.") from None
    else:
        pred = np.asarray(predictions, dtype=float)
        if pred.shape != lower.shape:
            raise AllocationError("Predictions must align one-to-one with inventory items.")
    if not np.all(np.isfinite(pred)) or np.any(pred < 0):
        raise AllocationError("Model predictions must be finite and non-negative.")

    facts = feasibility(lower, upper, total_demand)
    result = {
        "rule": SWITCH_RULE,
        "power": number(power),
        "threshold": number(threshold),
        "stop_ids": keys,
        "feasible": facts["feasible"],
        "total_demand": facts["total_demand"],
        "lower_sum": facts["lower_sum"],
        "upper_sum": facts["upper_sum"],
        "canonical_allocation": [],
        "canonical_deviance": None,
        "vertex_count": 0,
        "best_deviance": None,
        "worst_deviance": None,
        "worst_allocation": None,
        "every_allocation_pass": False,
        "robust_pass": False,
        "allowed": False,
        "reasons": [],
    }
    if not facts["feasible"]:
        result["reasons"].append(
            "no_feasible_allocation: total demand is outside the sum of inventory bounds"
        )
        return result

    canonical = proportional_allocation(lower, upper, total_demand)
    canonical_dev = _deviance(canonical, pred, power)
    vertices = polytope_vertices(lower, upper, total_demand)

    worst_dev = -math.inf
    best_dev = math.inf
    worst_point = canonical
    for point in vertices:
        dev = _deviance(point, pred, power)
        if dev > worst_dev:
            worst_dev, worst_point = dev, point
        if dev < best_dev:
            best_dev = dev

    def jsonable(value):
        return number(value) if math.isfinite(value) else None

    # The project's existing handoff gate compares the six-decimal reported
    # statistic against the threshold, so judge the reported worst case too.
    worst_reported = jsonable(worst_dev)
    result.update({
        "canonical_allocation": [
            {"stop_id": key, "allocated_packs": number(float(x))}
            for key, x in zip(keys, canonical)
        ],
        "canonical_deviance": jsonable(canonical_dev),
        "vertex_count": len(vertices),
        "best_deviance": jsonable(best_dev),
        "worst_deviance": worst_reported,
        "worst_allocation": [
            {"stop_id": key, "allocated_packs": number(float(x))}
            for key, x in zip(keys, worst_point)
        ],
    })
    every_pass = worst_reported is not None and worst_reported <= threshold
    result["every_allocation_pass"] = bool(every_pass)
    result["robust_pass"] = bool(every_pass)
    result["allowed"] = bool(every_pass)
    if not every_pass:
        result["reasons"].append(
            f"robust_deviance_exceeded: worst-case {worst_reported} > threshold {threshold}"
        )
    return result


def compare_versions(rows, current_power=1.5, candidate_power=1.7, threshold=THRESHOLD):
    """Score two model parameter versions on the SAME deterministic holdout.

    The split is the project's fixed split (``algorithm.SEED``, 25%, stratified
    by the positive/zero refill label), so both versions are fit on the same
    training rows and scored on the same held-out records with the existing
    Tweedie deviance.
    """
    _ordered, history, _pending, train, test = algorithm.split_holdout(rows)
    actual = np.asarray([r["refill_packs"] for r in test], dtype=float)
    holdout_ids = [r["id"] for r in test]
    versions = {}
    for label, power in (("current", float(current_power)), ("candidate", float(candidate_power))):
        holdout = algorithm.predict(train, test, power)
        dev = _deviance(actual, holdout, power)
        mae = float(np.mean(np.abs(actual - holdout)))
        versions[label] = {
            "variance_power": number(power),
            "holdout_tweedie_deviance": number(dev) if math.isfinite(dev) else None,
            "holdout_mae_packs": number(mae),
            "meets_gate": bool(math.isfinite(dev) and dev <= threshold),
            "predicted_packs": [number(float(v)) for v in holdout],
        }
    delta = None
    if versions["current"]["holdout_tweedie_deviance"] is not None and \
            versions["candidate"]["holdout_tweedie_deviance"] is not None:
        delta = number(versions["candidate"]["holdout_tweedie_deviance"]
                      - versions["current"]["holdout_tweedie_deviance"])
    return {
        "metric": METRIC,
        "same_holdout": True,
        "split": {
            "seed": algorithm.SEED,
            "test_size": 0.25,
            "stratify": "positive_refill_label",
            "train_count": len(train),
            "holdout_count": len(test),
            "holdout_ids": holdout_ids,
        },
        "versions": versions,
        "deviance_delta_candidate_minus_current": delta,
        "candidate_is_no_worse": bool(delta is not None and delta <= 1e-9),
    }


def candidate_stop_predictions(rows, stop_ids, candidate_power):
    """Fit the candidate version on all measured history and predict the named
    stops (the stockout/盘点 stops), returning ``{stop_id: packs}``."""
    ordered = sorted(rows, key=lambda r: r["id"])
    by_id = {r["id"]: r for r in ordered}
    missing = [sid for sid in stop_ids if sid not in by_id]
    if missing:
        raise AllocationError(f"Inventory stop ids are not batch observation ids: {missing}")
    history = [r for r in ordered if r["observed"]]
    targets = [by_id[sid] for sid in stop_ids]
    estimates = algorithm.predict(history, targets, float(candidate_power))
    return {sid: float(value) for sid, value in zip(stop_ids, estimates)}


def evaluate_switch(rows, inventory, current_power=1.5, candidate_power=1.7, threshold=THRESHOLD):
    """Full switch assessment: shared-holdout comparison plus the robust
    bounded-allocation gate for the stockout stops.

    ``inventory`` is ``{"total_demand": T, "items": [...]}``. Each item may
    carry an explicit ``prediction``; otherwise the candidate model predicts
    that stop from the batch observations.

    The holdout comparison needs the same measured-balance as a normal run
    (ten zeros and ten positive refills). When a batch is too small for that
    split the comparison is reported as unavailable instead of masking the
    allocation gate, which is the decisive switch condition.
    """
    try:
        comparison = compare_versions(rows, current_power, candidate_power, threshold=threshold)
    except ValueError as error:
        comparison = {"available": False, "error": str(error)}
    items = list(inventory.get("items", []))
    total = inventory["total_demand"]
    explicit = {
        str(it["stop_id"]): float(it["prediction"])
        for it in items if isinstance(it, dict) and it.get("prediction") is not None
    }
    stop_ids = [str(it.get("stop_id", it.get("id"))) for it in items]
    predictions = dict(explicit)
    missing = [sid for sid in stop_ids if sid not in predictions]
    if missing:
        predictions.update(candidate_stop_predictions(rows, missing, candidate_power))
    gate = robust_allocation_gate(items, total, predictions,
                                  power=candidate_power, threshold=threshold)
    switch_allowed = bool(gate["feasible"] and gate["robust_pass"])
    reasons = list(gate["reasons"])
    if comparison.get("available", True) and \
            not comparison["versions"]["candidate"]["meets_gate"]:
        reasons.append("candidate_holdout_deviance_above_threshold")
    return {
        "rule": SWITCH_RULE,
        "comparison": comparison,
        "allocation_gate": gate,
        "switch_allowed": switch_allowed,
        "decision": "switch" if switch_allowed else "keep_current",
        "reasons": reasons,
    }


# ---------------------------------------------------------------------------
# Descriptive aliases for callers/tests that name the rule directly.
# ---------------------------------------------------------------------------

def allocate_demand(items, total_demand):
    """Canonical deterministic bounded apportionment (reporting allocation)."""
    _keys, lower, upper = _as_bounds(items)
    return proportional_allocation(lower, upper, total_demand)


def feasible_allocation(items, total_demand):
    """True iff at least one bounded apportionment of the total exists."""
    _keys, lower, upper = _as_bounds(items)
    return bool(feasibility(lower, upper, total_demand)["feasible"])


def worst_case_deviance(items, total_demand, predictions, power=1.5, threshold=THRESHOLD):
    """The maximum Tweedie deviance the new model can incur over every
    feasible allocation (exact, attained at a polytope vertex)."""
    return robust_allocation_gate(items, total_demand, predictions,
                                  power=power, threshold=threshold)


def should_switch(rows, inventory, current_power=1.5, candidate_power=1.7,
                  threshold=THRESHOLD):
    """Boolean form of the switch rule: feasible allocation AND the new
    version's deviation is not high under every allocation."""
    return bool(evaluate_switch(rows, inventory, current_power,
                               candidate_power, threshold)["switch_allowed"])


def switch_decision(rows, inventory, current_power=1.5, candidate_power=1.7,
                    threshold=THRESHOLD):
    """Same assessment as :func:`evaluate_switch`, under the business name."""
    return evaluate_switch(rows, inventory, current_power,
                           candidate_power, threshold)
