"""Input contract for 步道纸地图领取点印刷补给."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-map-pickup-tweedie'
TITLE = '步道纸地图领取点印刷补给'
METHOD = '复合 Poisson–Gamma Tweedie 回归'
TEAM = '迎溪步道协会三段巡访组的物料交接岗'
WORKFLOW = '巡访队出发前将纸地图交接箱送往领取点。一次巡访可能没有领图，也可能消耗多个小包，过时地图一律装满会积压，统一小包数又会在活动日断供。'
DOWNSTREAM = '给印刷与巡访组提供非负补给估算、按语言及剩余箱量的整箱分派和需要现场盘点的领取点。'
RESOURCE = 'trail-map-pickup-records'
SAMPLE_FILE = 'yingxi-map-pickup-M08.csv'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    station: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    language: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    scheduled_walkers: float = Field(ge=0, le=500)
    trail_open_hours: float = Field(ge=0, le=24)
    carryover_maps: float = Field(ge=0, le=500)
    event_day: int = Field(ge=0, le=1)
    minutes_to_route: float = Field(ge=0, le=240)
    refill_packs: float = Field(ge=0, le=150)
    observed: int = Field(ge=0, le=1)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    variance_power: float = Field(1.5, ge=1.1, le=1.9)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
