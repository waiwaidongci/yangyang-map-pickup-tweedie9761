"""Create the three local accounts and deterministic observations once.

Also seeds a small, idempotent supply-model-switch demo (a feasible bounded
inventory for the two out-of-range stops, one accepted print order with its
credential) so the new workflow is explorable after ``SEED_DEMO=true`` start.
The supply demo is fully guarded and isolated: any failure there is logged but
never rolls back or blocks the base users/dataset seed.
"""
import json
import logging

from src.config import settings
from src.database import pool
from src.domain.contract import SAMPLE_FILE
from src.domain.fixture import sample_rows
from src.enums import Role
from src.models import datasets, supply as supply_store, users
from src.schemas.datasets import DatasetInput
from src.schemas.supply import (
    AllocationItemInput,
    InventoryCountInput,
    InventoryInput,
    PrintOrderInput,
    SwitchEvaluateInput,
)
from src.security import password_digest
from src.services import supply as supply_service
from src.services.datasets import prepare

logger = logging.getLogger(__name__)

#: The M08 fixture flags exactly two stops beyond the historical range
#: (maps-149, maps-162); the demo inventory gives their demand bounds.
DEMO_INVENTORY = {
    "total_demand": 25.0,
    "items": [
        {"stop_id": "maps-149", "station": "trailhead-5",
         "demand_lower": 6.0, "demand_upper": 14.0, "prediction": 10.0},
        {"stop_id": "maps-162", "station": "trailhead-8",
         "demand_lower": 4.0, "demand_upper": 12.0, "prediction": 8.0},
    ],
}


def seed():
    if len(settings.demo_password) < 12:
        raise RuntimeError("Set DEMO_PASSWORD before seeding.")
    rows, checksum = prepare(DatasetInput(name=SAMPLE_FILE, rows=sample_rows()))
    with pool.connection() as conn:
        for role in Role:
            if users.by_username(conn, role.value) is None:
                users.insert(conn, role.value, role.value, password_digest(settings.demo_password))
        datasets.insert(conn, SAMPLE_FILE, checksum, rows, None)
        summary = conn.execute(
            "SELECT (SELECT count(*) FROM users) AS users, (SELECT count(*) FROM datasets) AS datasets"
        ).fetchone()

    result = dict(summary)
    try:
        result["supply_demo"] = seed_supply_workflow()
    except Exception as error:  # noqa: BLE001 - demo seed must not break startup
        logger.exception("Demo supply workflow seed failed: %s", error)
        result["supply_demo"] = {"status": "failed", "error": str(error)[:200]}
    return result


def seed_supply_workflow():
    with pool.connection() as conn:
        dataset = conn.execute(
            "SELECT id FROM datasets WHERE name=%s", (SAMPLE_FILE,),
        ).fetchone()
        analyst = users.by_username(conn, Role.ANALYST.value)
        if dataset is None or analyst is None:
            return {"status": "skipped", "reason": "base dataset or analyst missing"}
        dataset_id = dataset["id"]
        actor_id = analyst["id"]
        if supply_store.latest_state(conn, dataset_id) is not None:
            return {"status": "already_seeded"}

    inventory = InventoryInput(
        total_demand=DEMO_INVENTORY["total_demand"],
        items=[AllocationItemInput(**item) for item in DEMO_INVENTORY["items"]],
    )
    evaluation = supply_service.evaluate(
        SwitchEvaluateInput(
            dataset_id=dataset_id,
            current_variance_power=1.5,
            candidate_variance_power=1.7,
            threshold=4.8,
            inventory=inventory,
        ),
        actor_id,
    )
    count = supply_service.record_inventory(
        InventoryCountInput(
            dataset_id=dataset_id,
            total_demand=DEMO_INVENTORY["total_demand"],
            items=[AllocationItemInput(**item) for item in DEMO_INVENTORY["items"]],
            note="M08 演示盘点：两个超历史范围断供点的需求上下界",
        ),
        actor_id,
        correction=False,
    )
    order = supply_service.create_order(
        PrintOrderInput(
            dataset_id=dataset_id,
            model_version="tweedie:1.5",
            items=[
                {"stop_id": item["stop_id"], "station": item["station"],
                 "language": ("zh" if index == 0 else "en"),
                 "requested_boxes": 3, "prediction": item["prediction"]}
                for index, item in enumerate(DEMO_INVENTORY["items"])
            ],
        ),
        actor_id,
    )
    accepted = supply_service.accept_order(
        order["order"]["id"], actor_id, "demo-m08-accept-credential-key",
    )
    return {
        "status": "seeded",
        "evaluation_id": evaluation["evaluation_id"],
        "switch_allowed": evaluation["switch_allowed"],
        "count_revision": count["revision"],
        "order_id": str(order["order"]["id"]),
        "credential_code": accepted["credential_code"],
    }


if __name__ == "__main__":
    pool.open(wait=True)
    try:
        print(json.dumps(seed(), ensure_ascii=False, default=str))
    finally:
        pool.close()
