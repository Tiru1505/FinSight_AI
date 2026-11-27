"""FastAPI application factory.

Run locally (from the repo root):
    .venv/Scripts/uvicorn finsight.api.app:app --app-dir backend/src --port 8000 --reload
OpenAPI docs: http://127.0.0.1:8000/docs
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text

from finsight.api.deps import require_admin
from finsight.api.v1.assistant import router as assistant_router
from finsight.api.v1.auth import router as auth_router
from finsight.api.v1.backtests import router as backtests_router
from finsight.api.v1.forecasts import router as forecasts_router
from finsight.api.v1.replays import router as replays_router
from finsight.api.v1.routes import router as v1_router
from finsight.api.v1.schemas import Health, Ready
from finsight.core import metrics
from finsight.core.config import REPO_ROOT
from finsight.core.errors import install_error_handlers
from finsight.db.session import make_engine, make_session_factory

log = logging.getLogger("finsight.api")


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {"ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"), "level": record.levelname,
                   "logger": record.name, "msg": record.getMessage()}
        payload.update(getattr(record, "extra_fields", {}))
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def _configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    root = logging.getLogger("finsight")
    if not any(isinstance(h.formatter, JsonLogFormatter) for h in root.handlers):
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    root.propagate = False


def _alembic_head() -> str:
    cfg = Config(str(REPO_ROOT / "backend" / "alembic.ini"))
    return ScriptDirectory.from_config(cfg).get_current_head() or ""


def create_app(engine: Engine | None = None) -> FastAPI:
    _configure_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.engine = engine or make_engine()
        app.state.session_factory = make_session_factory(app.state.engine)
        app.state.alembic_head = _alembic_head()
        yield
        app.state.engine.dispose()

    docs_on = os.environ.get("FINSIGHT_API_DOCS", "true").lower() == "true"  # set false in production
    app = FastAPI(
        title="FinSight AI API",
        version="1.0.0",
        description="Educational, paper-trading research API. Not financial advice.",
        lifespan=lifespan,
        docs_url="/docs" if docs_on else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs_on else None,
    )
    install_error_handlers(app)

    origins = os.environ.get("FINSIGHT_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in origins.split(",") if o.strip()],
                       allow_methods=["GET", "POST", "DELETE"], allow_headers=["X-API-Key", "Content-Type"],
                       allow_credentials=True)

    @app.middleware("http")
    async def request_log(request: Request, call_next):
        request.state.request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        t0 = time.perf_counter()
        response = await call_next(request)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        response.headers["X-Request-ID"] = request.state.request_id
        route = request.scope.get("route")  # template like /api/v1/forecasts/{run_id}, never raw ids
        metrics.record(getattr(route, "path", "unmatched"), request.method, response.status_code, ms)
        log.info("request", extra={"extra_fields": {
            "request_id": request.state.request_id, "method": request.method,
            "path": request.url.path, "status": response.status_code, "ms": ms}})
        return response

    @app.get("/health", response_model=Health, tags=["ops"], summary="Liveness: the process is up")
    def health() -> Health:
        return Health(status="ok")

    @app.get("/ready", response_model=Ready, tags=["ops"], summary="Readiness: DB reachable and migrated",
             responses={503: {"model": Ready}})
    def ready(request: Request):
        checks: dict[str, str] = {}
        try:
            with request.app.state.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                checks["database"] = "ok"
                current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                head = request.app.state.alembic_head
                checks["migrations"] = "ok" if current == head else f"at {current}, head is {head}"
        except Exception as exc:  # reported, not raised: readiness must answer
            checks.setdefault("database", f"unavailable ({type(exc).__name__})")
            checks.setdefault("migrations", "unknown")
        ok = all(v == "ok" for v in checks.values())
        body = Ready(status="ready" if ok else "not_ready", checks=checks)
        return body if ok else JSONResponse(body.model_dump(), status_code=503)

    @app.get("/ops/metrics", tags=["ops"], summary="Request counts, latency and job/document totals (admin)",
             dependencies=[Depends(require_admin)])
    def ops_metrics(request: Request) -> dict:
        out = metrics.snapshot()
        with request.app.state.engine.connect() as conn:
            jobs = dict(conn.execute(text("SELECT status, count(*) FROM forecast_jobs GROUP BY status")).all())
            out["forecast_jobs"] = {k: int(v) for k, v in jobs.items()}
            out["documents"] = int(conn.execute(text("SELECT count(*) FROM documents")).scalar() or 0)
            out["assistant_queries_24h"] = int(conn.execute(text(
                "SELECT count(*) FROM assistant_queries WHERE created_at > now() - interval '24 hours'")).scalar() or 0)
            out["active_sessions"] = int(conn.execute(text(
                "SELECT count(*) FROM user_sessions WHERE expires_at > now()")).scalar() or 0)
        return out

    app.include_router(v1_router)
    app.include_router(forecasts_router)
    app.include_router(backtests_router)
    app.include_router(replays_router)
    app.include_router(assistant_router)
    app.include_router(auth_router)
    return app


app = create_app()
