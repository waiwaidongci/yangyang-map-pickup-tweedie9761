"""Request schemas for the supply-model switch, inventory corrections and
print-order acceptance workflow."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums import SwitchVerdict

STOP_ID_PATTERN = r"^[A-Za-z0-9._-]+$"
MODEL_VERSION_PATTERN = r"^[A-Za-z0-9._:@+/ -]+$"


class AllocationItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    stop_id: str = Field(min_length=1, max_length=48, pattern=STOP_ID_PATTERN)
    station: str = Field(default="", max_length=32, pattern=r"^[A-Za-z0-9._-]*$")
    demand_lower: float = Field(ge=0, le=1_000_000)
    demand_upper: float = Field(ge=0, le=1_000_000)
    # Optional explicit new-model prediction; otherwise the service fits the
    # candidate version on the batch and predicts this stop.
    prediction: float | None = Field(default=None, ge=0, le=1_000_000)

    def bounds(self):
        if self.demand_upper < self.demand_lower:
            raise ValueError(f"Demand upper bound is below lower bound for {self.stop_id}.")
        return self.demand_lower, self.demand_upper


class InventoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_demand: float = Field(ge=0, le=1_000_000)
    items: list[AllocationItemInput] = Field(min_length=1, max_length=500)


class SwitchEvaluateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: UUID
    current_variance_power: float = Field(default=1.5, ge=1.1, le=1.9)
    candidate_variance_power: float = Field(default=1.7, ge=1.1, le=1.9)
    threshold: float = Field(default=4.8, gt=0, le=1_000)
    # When omitted the endpoint only returns the same-holdout version
    # comparison; the switch gate needs the stockout inventory bounds.
    inventory: InventoryInput | None = None


class SwitchDecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    verdict: SwitchVerdict
    note: str = Field(min_length=8, max_length=600)


class InventoryCountInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    dataset_id: UUID
    total_demand: float = Field(ge=0, le=1_000_000)
    items: list[AllocationItemInput] = Field(min_length=1, max_length=500)
    note: str = Field(default="", max_length=600)


class PrintOrderItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    stop_id: str = Field(min_length=1, max_length=48, pattern=STOP_ID_PATTERN)
    station: str = Field(default="", max_length=32, pattern=r"^[A-Za-z0-9._-]*$")
    language: str = Field(default="", max_length=32, pattern=r"^[A-Za-z0-9._-]*$")
    requested_boxes: int = Field(default=0, ge=0, le=5000)
    expected_refill_packs: float | None = Field(default=None, ge=0, le=1_000_000)
    prediction: float | None = Field(default=None, ge=0, le=1_000_000)


class PrintOrderInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    dataset_id: UUID
    run_id: UUID | None = None
    evaluation_id: UUID | None = None
    order_ref: str | None = Field(default=None, min_length=1, max_length=96,
                                 pattern=r"^[A-Za-z0-9._:-]+$")
    model_version: str | None = Field(default=None, min_length=1, max_length=64,
                                     pattern=MODEL_VERSION_PATTERN)
    items: list[PrintOrderItemInput] = Field(default_factory=list, max_length=500)
