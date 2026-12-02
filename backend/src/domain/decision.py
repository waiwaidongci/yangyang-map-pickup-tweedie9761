"""Handoff criterion for 步道纸地图领取点印刷补给."""


RULE = {"metric": 'holdout_tweedie_deviance', "operator": '<=', "threshold": 4.8,
        "success_action": 'pack_trail_map_handoff_boxes', "fallback_action": 'recount_trailhead_map_station'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
