"""Business orchestration for the supply-model switch workflow.

Concurrency and idempotency guarantees (see the handover spec):

* Every state-changing operation on a batch first takes a transaction-scoped
  advisory lock keyed by the batch id, so 接印 (acceptance) and 盘点更正
  (inventory correction) for the same batch linearize. The transaction that
  commits first is the one “入账”; the second observes the committed state.
* A print order already accepted always returns its ORIGINAL acceptance
  credential. Retrying an acceptance with the same ``Idempotency-Key`` returns
  the same ledger credential and never inserts a second order/acceptance.
* A correction moves every still-``pending`` order of the batch to
  ``awaiting_revalidation``; accepted orders are left bound to their original
  model version and print as accepted.
"""

import re
import secrets
from uuid import uuid4

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from src.database import pool
from src.domain import supply_switch
from src.enums import InventoryKind, LedgerEntry, PrintOrderStatus, SwitchVerdict
from src.errors import Problem
from src.models import audit, datasets as dataset_model, runs as runs_model, supply as store

POWER_RE = re.compile(r"(\d(?:\.\d+)?)")
DEFAULT_POWER = 1.5
CREDENTIAL_PREFIX = "CM"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def lock_batch(conn, dataset_id) -> None:
    """Serialize all supply workflow transactions for one batch."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                 (f"supply:{dataset_id}",))


def get_dataset(conn, dataset_id):
    dataset = dataset_model.retrieve(conn, dataset_id)
    if dataset is None:
        raise Problem(404, "dataset_missing", "Observation batch was not found.")
    return dataset


def model_power(model_version: str | None) -> float:
    if not model_version:
        return DEFAULT_POWER
    match = POWER_RE.search(model_version)
    if match:
        value = float(match.group(1))
        if 1.1 <= value <= 1.9:
            return value
    return DEFAULT_POWER


def version_from_run(run) -> str | None:
    parameters = run.get("parameters") if run else None
    if isinstance(parameters, dict) and "variance_power" in parameters:
        return f"tweedie:{parameters['variance_power']}"
    return None


def predictions_for_gate(gate_items, order_items, rows, power):
    """Align model predictions to the inventory gate stops.

    Order lines may carry an explicit prediction/expected packs; any stop not
    covered is predicted by the candidate-version fit on the batch rows.
    """
    predicted = {}
    for item in order_items or []:
        if not isinstance(item, dict):
            continue
        value = item.get("prediction")
        if value is None:
            value = item.get("expected_refill_packs")
        if value is not None:
            predicted[str(item["stop_id"])] = float(value)
    missing = [str(item["stop_id"]) for item in gate_items
               if str(item["stop_id"]) not in predicted]
    if missing:
        predicted.update(supply_switch.candidate_stop_predictions(rows, missing, power))
    return [predicted[str(item["stop_id"])] for item in gate_items]


def count_view(count, items=None):
    view = dict(count)
    for key in ("total_demand",):
        if key in view and view[key] is not None:
            view[key] = float(view[key])
    if items is not None:
        view["items"] = [
            {**dict(item),
             "demand_lower": float(item["demand_lower"]),
             "demand_upper": float(item["demand_upper"])}
            for item in items
        ]
    return view


def order_view(order):
    view = dict(order)
    # psycopg returns jsonb already decoded; ensure plain JSON types.
    view["items"] = order.get("items") or []
    view["gate_snapshot"] = order.get("gate_snapshot")
    return view


def acceptance_view(acceptance, order=None, *, replayed):
    view = dict(acceptance)
    if order is not None:
        view["order"] = order_view(order)
    view["replayed"] = bool(replayed)
    return view


# ---------------------------------------------------------------------------
# Model switch evaluation and final reviewer decision
# ---------------------------------------------------------------------------

def evaluate(data, actor_id):
    with pool.connection() as conn:
        dataset = get_dataset(conn, data.dataset_id)
        rows = dataset["rows"]
        if data.inventory is None:
            try:
                comparison = supply_switch.compare_versions(
                    rows, data.current_variance_power, data.candidate_variance_power)
            except ValueError as error:
                raise Problem(422, "invalid_observations", str(error)) from None
            assessment = {
                "comparison": comparison,
                "allocation_gate": None,
                "switch_allowed": None,
                "decision": None,
                "reasons": ["inventory_required_for_switch_gate"],
            }
            total_demand = 0.0
        else:
            inventory = {
                "total_demand": data.inventory.total_demand,
                "items": [item.model_dump() for item in data.inventory.items],
            }
            try:
                assessment = supply_switch.evaluate_switch(
                    rows, inventory,
                    current_power=data.current_variance_power,
                    candidate_power=data.candidate_variance_power,
                    threshold=data.threshold,
                )
            except supply_switch.AllocationError as error:
                raise Problem(422, "invalid_allocation_input", str(error)) from None
            total_demand = data.inventory.total_demand

        evaluation = store.insert_evaluation(
            conn, dataset_id=data.dataset_id, actor_id=actor_id,
            current_power=data.current_variance_power,
            candidate_power=data.candidate_variance_power,
            threshold=data.threshold, total_demand=total_demand,
            payload=assessment, switch_allowed=bool(assessment["switch_allowed"]),
        )
        ledger = store.insert_ledger(
            conn, dataset_id=data.dataset_id,
            entry_type=LedgerEntry.SWITCH_EVALUATED, ref_id=evaluation["id"],
            actor_id=actor_id,
            payload={"switch_allowed": assessment["switch_allowed"],
                     "candidate_power": data.candidate_variance_power},
        )
        audit.record(conn, actor_id, "supply.switch_evaluated", evaluation["id"],
                     {"switch_allowed": assessment["switch_allowed"],
                      "ledger_seq": ledger["seq"]})
        return {"evaluation_id": str(evaluation["id"]),
                "ledger_seq": ledger["seq"],
                **assessment}


def list_evaluations(limit, offset):
    with pool.connection() as conn:
        return store.list_evaluations(conn, limit, offset)


def evaluation_detail(evaluation_id):
    with pool.connection() as conn:
        evaluation = store.get_evaluation(conn, evaluation_id)
    if evaluation is None:
        raise Problem(404, "evaluation_missing", "Model switch evaluation was not found.")
    return dict(evaluation)


def decide(evaluation_id, actor_id, data):
    with pool.connection() as conn:
        evaluation = store.get_evaluation(conn, evaluation_id)
        if evaluation is None:
            raise Problem(404, "evaluation_missing", "Model switch evaluation was not found.")
        if evaluation["decision"] is not None:
            if evaluation["decision"] == data.verdict.value and \
                    evaluation["decision_note"] == data.note:
                return dict(evaluation)
            raise Problem(409, "switch_decision_finalized",
                           "This evaluation already has a final switch decision.")
        if data.verdict == SwitchVerdict.SWITCH and not evaluation["switch_allowed"]:
            raise Problem(409, "switch_gate_not_met",
                           "The allocation feasibility and worst-case deviation gate was not met.")
        updated = store.set_decision(conn, evaluation_id, actor_id,
                                     data.verdict.value, data.note)
        store.insert_ledger(
            conn, dataset_id=evaluation["dataset_id"],
            entry_type=LedgerEntry.SWITCH_DECIDED, ref_id=evaluation_id,
            actor_id=actor_id,
            payload={"verdict": data.verdict.value, "note": data.note},
        )
        audit.record(conn, actor_id, "supply.switch_decided", evaluation_id,
                     {"verdict": data.verdict.value})
        return dict(updated)


# ---------------------------------------------------------------------------
# Inventory counts and late corrections
# ---------------------------------------------------------------------------

def record_inventory(data, actor_id, *, correction: bool):
    for item in data.items:
        try:
            item.bounds()
        except ValueError as error:
            raise Problem(422, "invalid_inventory_bounds", str(error)) from None

    with pool.connection() as conn:
        dataset = get_dataset(conn, data.dataset_id)
        lock_batch(conn, data.dataset_id)
        revision = store.next_revision(conn, data.dataset_id)
        kind = InventoryKind.CORRECTION if correction else InventoryKind.COUNT
        count = store.insert_count(
            conn, dataset_id=data.dataset_id, revision=revision, kind=kind.value,
            total_demand=data.total_demand, note=data.note, actor_id=actor_id,
        )
        items = [item.model_dump() for item in data.items]
        store.insert_count_items(conn, count["id"], items)
        store.upsert_state(conn, data.dataset_id, count["id"], revision)

        affected = []
        if correction:
            # 更正一入账：受影响批次里所有未接印单转入待重验；已接的不动。
            affected = store.cascade_pending_to_revalidation(conn, data.dataset_id)

        entry_type = (LedgerEntry.INVENTORY_CORRECTED if correction
                      else LedgerEntry.INVENTORY_COUNTED)
        ledger = store.insert_ledger(
            conn, dataset_id=data.dataset_id, entry_type=entry_type,
            ref_id=count["id"], actor_id=actor_id,
            payload={"revision": revision, "kind": kind.value,
                     "total_demand": data.total_demand, "item_count": len(items),
                     "affected_order_ids": affected},
        )
        audit.record(
            conn, actor_id,
            "inventory.corrected" if correction else "inventory.counted",
            count["id"],
            {"revision": revision, "items": len(items), "affected_orders": len(affected)},
        )
        rows = store.list_items(conn, count["id"])
        return {
            "count": count_view(count, rows),
            "revision": revision,
            "kind": kind.value,
            "affected_order_ids": affected,
            "ledger_seq": ledger["seq"],
        }


def list_counts(dataset_id, limit, offset):
    with pool.connection() as conn:
        rows = store.list_counts(conn, dataset_id, limit, offset)
        return [count_view(row) for row in rows]


def count_detail(count_id):
    with pool.connection() as conn:
        count = store.get_count(conn, count_id)
        if count is None:
            raise Problem(404, "inventory_count_missing", "Inventory count was not found.")
        items = store.list_items(conn, count_id)
        return count_view(count, items)


def latest_inventory(dataset_id):
    with pool.connection() as conn:
        get_dataset(conn, dataset_id)
        state = store.latest_state(conn, dataset_id)
        if state is None:
            return {"dataset_id": dataset_id, "latest": None}
        count = store.get_count(conn, state["latest_count_id"])
        items = store.list_items(conn, count["id"])
        return {"dataset_id": dataset_id, "latest": count_view(count, items)}


# ---------------------------------------------------------------------------
# Print orders and acceptance (接印)
# ---------------------------------------------------------------------------

def create_order(data, actor_id):
    with pool.connection() as conn:
        dataset = get_dataset(conn, data.dataset_id)
        lock_batch(conn, data.dataset_id)

        run = None
        if data.run_id is not None:
            run = runs_model.retrieve(conn, data.run_id)
            if run is None:
                raise Problem(404, "run_missing", "The referenced model run was not found.")
            if str(run["dataset_id"]) != str(data.dataset_id):
                raise Problem(409, "run_dataset_mismatch",
                               "The run belongs to a different observation batch.")

        if data.evaluation_id is not None:
            evaluation = store.get_evaluation(conn, data.evaluation_id)
            if evaluation is None or str(evaluation["dataset_id"]) != str(data.dataset_id):
                raise Problem(404, "evaluation_missing",
                               "The referenced switch evaluation was not found.")

        items = [item.model_dump() for item in data.items]
        if not items and run is not None and run.get("report"):
            records = run["report"].get("artifact", {}).get("records", [])
            items = [
                {"stop_id": record["id"], "station": record.get("station", ""),
                 "language": record.get("language", ""),
                 "requested_boxes": int(record.get("requested_boxes") or 0),
                 "expected_refill_packs": record.get("expected_refill_packs")}
                for record in records
            ]
        if not items:
            raise Problem(422, "print_items_required",
                          "Provide print order items or a successful run to derive them.")

        model_version = data.model_version or version_from_run(run) or f"tweedie:{DEFAULT_POWER}"

        # Snapshot the gate against the newest count that already exists.
        gate_snapshot = None
        validated_revision = None
        state = store.latest_state(conn, data.dataset_id)
        if state is not None:
            count = store.get_count(conn, state["latest_count_id"])
            gate_items = [dict(row) for row in store.list_items(conn, count["id"])]
            try:
                predictions = predictions_for_gate(
                    gate_items, items, dataset["rows"], model_power(model_version))
                gate_snapshot = supply_switch.robust_allocation_gate(
                    gate_items, float(count["total_demand"]), predictions,
                    power=model_power(model_version))
                validated_revision = state["latest_revision"]
            except supply_switch.AllocationError as error:
                raise Problem(422, "invalid_allocation_input", str(error)) from None

        try:
            order = store.insert_order(
                conn, dataset_id=data.dataset_id, actor_id=actor_id,
                model_version=model_version, items=items, run_id=data.run_id,
                evaluation_id=data.evaluation_id, order_ref=data.order_ref,
                status=PrintOrderStatus.PENDING.value,
                gate_snapshot=gate_snapshot, validated_revision=validated_revision,
            )
        except UniqueViolation:
            raise Problem(409, "order_ref_conflict",
                           "An order with this order_ref already exists for the batch.") from None

        ledger = store.insert_ledger(
            conn, dataset_id=data.dataset_id,
            entry_type=LedgerEntry.ORDER_CREATED, ref_id=order["id"],
            actor_id=actor_id,
            payload={"model_version": model_version, "item_count": len(items),
                     "order_ref": data.order_ref},
        )
        audit.record(conn, actor_id, "print_order.created", order["id"],
                     {"model_version": model_version, "items": len(items),
                      "ledger_seq": ledger["seq"]})
        return {"order": order_view(order), "ledger_seq": ledger["seq"]}


def _revalidate(conn, order, dataset):
    """Run the latest-count robust gate for an order awaiting revalidation."""
    state = store.latest_state(conn, order["dataset_id"])
    if state is None:
        return order.get("gate_snapshot"), order.get("validated_revision"), False
    count = store.get_count(conn, state["latest_count_id"])
    gate_items = [dict(row) for row in store.list_items(conn, count["id"])]
    power = model_power(order["model_version"])
    try:
        predictions = predictions_for_gate(
            gate_items, order.get("items") or [], dataset["rows"], power)
        gate = supply_switch.robust_allocation_gate(
            gate_items, float(count["total_demand"]), predictions, power=power)
    except supply_switch.AllocationError as error:
        raise Problem(422, "invalid_allocation_input", str(error)) from None
    return gate, state["latest_revision"], True


def accept_order(order_id, actor_id, idempotency_key=None):
    key = idempotency_key or None
    with pool.connection() as conn:
        plain = store.get_order(conn, order_id)
        if plain is None:
            raise Problem(404, "print_order_missing", "Print order was not found.")
        dataset_id = plain["dataset_id"]

        # Single lock anchor per batch: accept vs correction linearize here.
        lock_batch(conn, dataset_id)
        order = store.get_order(conn, order_id, lock=True)

        # Retry with the same idempotency key returns the original credential.
        if key:
            prior_key = store.get_acceptance_by_key(conn, actor_id, key)
            if prior_key is not None:
                if str(prior_key["print_order_id"]) != str(order_id):
                    raise Problem(409, "idempotency_key_conflict",
                                  "This Idempotency-Key was already used for another print order.")
                return acceptance_view(prior_key, order, replayed=True)

        # Any retry of an already accepted order returns its original receipt.
        original = store.get_acceptance_by_order(conn, order_id)
        if original is not None:
            return acceptance_view(original, order, replayed=True)

        if order["status"] == PrintOrderStatus.CANCELLED.value:
            raise Problem(409, "order_cancelled", "A cancelled print order cannot be accepted.")

        dataset = get_dataset(conn, dataset_id)
        state = store.latest_state(conn, dataset_id)
        needs_revalidation = (
            order["status"] == PrintOrderStatus.AWAITING_REVALIDATION.value
            or (state is not None and (
                order["validated_revision"] is None
                or state["latest_revision"] > order["validated_revision"]))
        )

        gate_snapshot = order.get("gate_snapshot")
        validated_revision = order.get("validated_revision")
        revalidated = False
        if needs_revalidation and state is not None:
            gate_snapshot, validated_revision, revalidated = _revalidate(conn, order, dataset)
            if not gate_snapshot.get("allowed"):
                # Persist the failed revalidation snapshot, then refuse; the
                # order remains unaccepted and waits for a corrected count.
                conn.execute(
                    "UPDATE print_orders SET gate_snapshot=%s, updated_at=now() WHERE id=%s",
                    (Jsonb(gate_snapshot), order_id),
                )
                raise Problem(
                    409, "revalidation_failed",
                    "Latest inventory did not pass the feasible-allocation and robust "
                    "deviation check; the unaccepted order waits for revalidation.",
                )

        acceptance_id = uuid4()
        credential_code = f"{CREDENTIAL_PREFIX}-{secrets.token_hex(8).upper()}"
        ledger = store.insert_ledger(
            conn, dataset_id=dataset_id, entry_type=LedgerEntry.PRINT_ACCEPTED,
            ref_id=acceptance_id, actor_id=actor_id,
            payload={"print_order_id": str(order_id),
                     "model_version": order["model_version"],
                     "revalidated": revalidated,
                     "idempotency_key": key},
        )
        try:
            acceptance = store.insert_acceptance(
                conn, acceptance_id=acceptance_id, credential_code=credential_code,
                order_id=order_id, dataset_id=dataset_id, actor_id=actor_id,
                idempotency_key=key, model_version=order["model_version"],
                revalidated=revalidated, gate_snapshot=gate_snapshot or {},
                ledger_seq=ledger["seq"],
            )
        except UniqueViolation:
            # The per-batch advisory lock serializes same-order retries; a
            # conflict here means the key/order was claimed by another
            # concurrent transaction. Surface the idempotency conflict cleanly.
            raise Problem(409, "acceptance_conflict",
                          "The acceptance was already recorded by a concurrent request; "
                          "retry the same idempotency key to receive the original credential.") from None
        updated = store.mark_accepted(
            conn, order_id, gate_snapshot or {}, validated_revision)
        audit.record(conn, actor_id, "print.accepted", order_id,
                     {"credential_code": credential_code,
                      "ledger_seq": ledger["seq"], "revalidated": revalidated})
        return acceptance_view(acceptance, updated, replayed=False)


def order_detail(order_id):
    with pool.connection() as conn:
        order = store.get_order(conn, order_id)
        if order is None:
            raise Problem(404, "print_order_missing", "Print order was not found.")
        acceptance = store.get_acceptance_by_order(conn, order_id)
        view = order_view(order)
        if acceptance is not None:
            view["acceptance"] = dict(acceptance)
        return view


def list_orders(dataset_id, status, limit, offset):
    with pool.connection() as conn:
        rows = store.list_orders(conn, dataset_id, status.value if status else None,
                                 limit, offset)
        return [order_view(row) for row in rows]


def credential(order_id):
    with pool.connection() as conn:
        order = store.get_order(conn, order_id)
        if order is None:
            raise Problem(404, "print_order_missing", "Print order was not found.")
        acceptance = store.get_acceptance_by_order(conn, order_id)
    if acceptance is None:
        raise Problem(404, "credential_missing",
                      "The print order has not been accepted yet.")
    return acceptance_view(acceptance, order, replayed=False)


def ledger(dataset_id, limit):
    with pool.connection() as conn:
        get_dataset(conn, dataset_id)
        rows = store.list_ledger(conn, dataset_id, limit)
        return [dict(row) for row in rows]
