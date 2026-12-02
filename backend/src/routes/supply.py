"""HTTP surface for the supply-model switch, inventory corrections and the
print-order acceptance (接印) workflow."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.enums import PrintOrderStatus, Role
from src.errors import Problem
from src.schemas.supply import (
    InventoryCountInput,
    PrintOrderInput,
    SwitchDecisionInput,
    SwitchEvaluateInput,
)
from src.security import current_user, require
from src.services import supply

router = APIRouter(tags=["Supply model switch and print handoff"])


def _quota(key: str, limit: int, code: str, message: str) -> None:
    if not write_allowed(key, limit):
        raise Problem(429, code, message)


# ---------------------------------------------------------------------------
# Two-version comparison and the bounded-allocation switch gate
# ---------------------------------------------------------------------------

@router.post("/supply-switch/evaluations", status_code=201)
def evaluate_switch(
    data: SwitchEvaluateInput,
    user=Depends(require(Role.ANALYST)),
):
    _quota(f"switch-eval:{user['id']}", 60, "switch_eval_limited", "Evaluation quota reached.")
    return supply.evaluate(data, user["id"])


@router.get("/supply-switch/evaluations")
def list_switch_evaluations(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return supply.list_evaluations(limit, offset)


@router.get("/supply-switch/evaluations/{evaluation_id}")
def get_switch_evaluation(evaluation_id: UUID, _user=Depends(current_user)):
    return supply.evaluation_detail(evaluation_id)


@router.put("/supply-switch/evaluations/{evaluation_id}/decision")
def decide_switch(
    evaluation_id: UUID,
    data: SwitchDecisionInput,
    user=Depends(require(Role.REVIEWER)),
):
    return supply.decide(evaluation_id, user["id"], data)


# ---------------------------------------------------------------------------
# Inventory counts and late corrections
# ---------------------------------------------------------------------------

@router.post("/inventory-counts", status_code=201)
def record_count(
    data: InventoryCountInput,
    user=Depends(require(Role.ANALYST)),
):
    _quota(f"inventory:{user['id']}", 120, "inventory_limited", "Inventory quota reached.")
    return supply.record_inventory(data, user["id"], correction=False)


@router.post("/inventory-corrections", status_code=201)
def correct_count(
    data: InventoryCountInput,
    user=Depends(require(Role.ANALYST)),
):
    _quota(f"inventory:{user['id']}", 120, "inventory_limited", "Inventory quota reached.")
    return supply.record_inventory(data, user["id"], correction=True)


@router.get("/inventory-counts")
def list_inventory_counts(
    dataset_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return supply.list_counts(dataset_id, limit, offset)


@router.get("/inventory-counts/{count_id}")
def get_inventory_count(count_id: UUID, _user=Depends(current_user)):
    return supply.count_detail(count_id)


@router.get("/batches/{dataset_id}/inventory/latest")
def latest_inventory(dataset_id: UUID, _user=Depends(current_user)):
    return supply.latest_inventory(dataset_id)


@router.get("/batches/{dataset_id}/supply-ledger")
def supply_ledger(
    dataset_id: UUID,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    _user=Depends(require(Role.REVIEWER)),
):
    return supply.ledger(dataset_id, limit)


# ---------------------------------------------------------------------------
# Print orders and acceptance
# ---------------------------------------------------------------------------

@router.post("/print-orders", status_code=201)
def create_print_order(
    data: PrintOrderInput,
    user=Depends(require(Role.ANALYST)),
):
    _quota(f"print-order:{user['id']}", 300, "print_order_limited", "Print order quota reached.")
    return supply.create_order(data, user["id"])


@router.get("/print-orders")
def list_print_orders(
    dataset_id: UUID | None = None,
    status: PrintOrderStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return supply.list_orders(dataset_id, status, limit, offset)


@router.get("/print-orders/{order_id}")
def get_print_order(order_id: UUID, _user=Depends(current_user)):
    return supply.order_detail(order_id)


@router.post("/print-orders/{order_id}/accept")
def accept_print_order(
    order_id: UUID,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    _quota(f"print-accept:{user['id']}", 600, "print_accept_limited", "Acceptance quota reached.")
    return supply.accept_order(order_id, user["id"], key)


@router.get("/print-orders/{order_id}/credential")
def print_credential(order_id: UUID, _user=Depends(current_user)):
    return supply.credential(order_id)
