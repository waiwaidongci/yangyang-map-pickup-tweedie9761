from contextlib import asynccontextmanager
import logging

from typing import Annotated

from fastapi import Depends, FastAPI, Query

from src.cache import client
from src.config import settings
from src.database import migrate, pool
from src.domain import contract, decision, supply_switch
from src.enums import Role
from src.errors import configure_errors
from src.middleware import limit_body, request_context
from src.models import audit
from src.routes import auth, datasets, reviews, runs, supply
from src.security import require


@asynccontextmanager
async def lifespan(_app):
    settings.validate()
    pool.open(wait=True)
    try:
        migrate()
        if settings.seed_demo:
            from scripts.seed_demo import seed
            try:
                seed()
            except Exception:
                logging.getLogger(__name__).exception("Demo seed failed")
        yield
    finally:
        client.close()
        pool.close()


app = FastAPI(title=contract.TITLE, description=contract.WORKFLOW, version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)
configure_errors(app)
app.middleware("http")(limit_body)
app.middleware("http")(request_context)
for router in (auth.router, datasets.router, runs.router, reviews.router, supply.router):
    app.include_router(router, prefix="/api")


@app.get("/healthz", tags=["Operations"])
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1").fetchone()
    client.ping()
    return {"status": "healthy", "project": contract.SLUG, "postgres": "ready", "redis": "ready"}


@app.get("/api/workflow", tags=["Operations"])
def workflow():
    return {
        "project": contract.SLUG, "title": contract.TITLE, "method": contract.METHOD,
        "team": contract.TEAM, "workflow": contract.WORKFLOW, "downstream": contract.DOWNSTREAM,
        "resource": f"/api/{contract.RESOURCE}", "sample_file": contract.SAMPLE_FILE,
        "observation": contract.Observation.model_json_schema(),
        "parameters": contract.Parameters.model_json_schema(),
        "handoff_rule": decision.RULE, "handoff_route": "/api/runs/{run_id}/release/trail-map-refill-bundles",
        "supply_switch": {
            "rule": supply_switch.SWITCH_RULE,
            "compare_route": "/api/supply-switch/evaluations",
            "decision_route": "/api/supply-switch/evaluations/{evaluation_id}/decision",
            "inventory_count_route": "/api/inventory-counts",
            "inventory_correction_route": "/api/inventory-corrections",
            "latest_inventory_route": "/api/batches/{dataset_id}/inventory/latest",
            "print_order_route": "/api/print-orders",
            "accept_route": "/api/print-orders/{order_id}/accept",
            "credential_route": "/api/print-orders/{order_id}/credential",
            "ledger_route": "/api/batches/{dataset_id}/supply-ledger",
            "idempotency_header": "Idempotency-Key",
        },
    }


@app.get("/api/audit", tags=["Operations"])
def recent_audit(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    _user=Depends(require(Role.REVIEWER)),
):
    with pool.connection() as conn:
        return audit.recent(conn, limit)
