from enum import StrEnum


class Role(StrEnum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    READER = "reader"


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Verdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class SwitchVerdict(StrEnum):
    SWITCH = "switch"
    KEEP = "keep"


class InventoryKind(StrEnum):
    COUNT = "count"
    CORRECTION = "correction"


class PrintOrderStatus(StrEnum):
    PENDING = "pending"
    AWAITING_REVALIDATION = "awaiting_revalidation"
    ACCEPTED = "accepted"
    PRINTED = "printed"
    CANCELLED = "cancelled"


class LedgerEntry(StrEnum):
    SWITCH_EVALUATED = "switch.evaluated"
    SWITCH_DECIDED = "switch.decided"
    INVENTORY_COUNTED = "inventory.counted"
    INVENTORY_CORRECTED = "inventory.corrected"
    ORDER_CREATED = "print_order.created"
    PRINT_ACCEPTED = "print.accepted"
