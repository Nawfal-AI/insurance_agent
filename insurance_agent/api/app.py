"""HTTP layer. Thin by design: authentication, request/response models and error mapping only —
all behaviour lives in AgentService."""
from __future__ import annotations

import hmac
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from insurance_agent import __version__
from insurance_agent.observability.logging import log_event
from insurance_agent.security.auth import AuthError, Principal
from insurance_agent.service import AgentService, ServiceError

log = logging.getLogger("insurance_agent.http")
STATIC_DIR = Path(__file__).resolve().parents[2] / "static"
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class AskRequest(BaseModel):
    question: str = Field(max_length=4000)
    history: list[Turn] = Field(default_factory=list, max_length=50)


class AskResponse(BaseModel):
    run_id: str
    trace_id: str
    status: Literal["completed", "pending_approval", "failed"]
    answer: str = ""
    grounded: bool | None = None
    citations: list[str] = []
    tool_calls: list[dict] = []
    usage: dict = {}
    failure_stage: str | None = None
    pending: dict | None = None
    flags: list[str] = []
    latency_ms: float = 0.0
    steps: int = 0


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str = Field(default="", max_length=500)


class FeedbackRequest(BaseModel):
    run_id: str
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=500)


def get_service(request: Request) -> AgentService:
    return request.app.state.service


def get_principal(request: Request, x_api_key: str | None = Header(default=None)) -> Principal:
    try:
        return request.app.state.service.authenticate(x_api_key)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc), headers={"WWW-Authenticate": "ApiKey"}) from exc


def create_app(service: AgentService | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.service is None:
            app.state.service = AgentService.build()
        yield

    app = FastAPI(title="Insurance Coverage-Check Agent", version=__version__, lifespan=lifespan,
                  docs_url="/docs" if os.environ.get("ENVIRONMENT", "development") != "production" else None,
                  redoc_url=None)
    app.state.service = service

    origins = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()]
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"],
                           allow_headers=["X-API-Key", "Content-Type"])

    @app.middleware("http")
    async def observe(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _SAFE_ID.match(incoming) else uuid.uuid4().hex
        start = time.monotonic()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            latency = (time.monotonic() - start) * 1000
            route = request.scope.get("route")
            template = getattr(route, "path", "unmatched")
            svc = request.app.state.service
            if svc is not None:
                svc.metrics.inc("http_requests_total", route=template, method=request.method, status=status)
                svc.metrics.observe("http_request_latency_ms", latency, route=template)
            log_event(log, "http_request", request_id=request_id, method=request.method, path=request.url.path,
                      status=status, latency_ms=round(latency, 1))
            if "response" in locals():
                response.headers["X-Request-ID"] = request_id
                response.headers["X-Latency-Ms"] = str(round(latency, 1))
                response.headers["X-Content-Type-Options"] = "nosniff"
                response.headers["Cache-Control"] = "no-store"

    @app.exception_handler(ServiceError)
    async def service_error(_: Request, exc: ServiceError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.message, "code": exc.code})

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("unhandled error")
        return JSONResponse(status_code=500, content={"detail": "Internal error. Quote the X-Request-ID header "
                                                                "when contacting support.", "code": "internal_error"})

    # ------------------------------------------------------------------ public --
    @app.get("/")
    def ui():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/health")
    def health():
        """Liveness only: the process is up. Used by the container HEALTHCHECK."""
        return {"status": "ok", "version": __version__}

    @app.get("/ready")
    def ready(svc: AgentService = Depends(get_service)):
        """Readiness: store reachable, index loaded, LLM client configured. Used by the ALB target group."""
        info = svc.ready()
        return JSONResponse(status_code=200 if info["ready"] else 503, content=info)

    # -------------------------------------------------------------- authenticated --
    def _ask(body: AskRequest, svc: AgentService, principal: Principal) -> dict:
        return svc.ask(principal, body.question, [t.model_dump() for t in body.history])

    @app.get("/v1/me")
    def me(principal: Principal = Depends(get_principal)):
        """Identity behind the API key (used by the UI to show who is signed in)."""
        return {"user": principal.user, "role": principal.role}

    @app.post("/v1/ask", response_model=AskResponse)
    def ask(body: AskRequest, svc: AgentService = Depends(get_service), principal: Principal = Depends(get_principal)):
        return _ask(body, svc, principal)

    @app.post("/ask", response_model=AskResponse, include_in_schema=False)     # backwards-compatible alias
    def ask_legacy(body: AskRequest, svc: AgentService = Depends(get_service),
                   principal: Principal = Depends(get_principal)):
        return _ask(body, svc, principal)

    @app.get("/v1/runs/{run_id}")
    def get_run(run_id: str, svc: AgentService = Depends(get_service), principal: Principal = Depends(get_principal)):
        return svc.get_run(principal, run_id)

    @app.get("/v1/approvals/pending")
    def pending(svc: AgentService = Depends(get_service), principal: Principal = Depends(get_principal)):
        return {"pending": svc.list_pending(principal)}

    @app.post("/v1/approvals/{run_id}/decision", response_model=AskResponse)
    def decide(run_id: str, body: DecisionRequest, svc: AgentService = Depends(get_service),
               principal: Principal = Depends(get_principal)):
        return svc.decide_approval(principal, run_id, body.decision, body.comment)

    @app.post("/v1/feedback")
    def feedback(body: FeedbackRequest, svc: AgentService = Depends(get_service),
                 principal: Principal = Depends(get_principal)):
        return svc.feedback(principal, body.run_id, body.rating, body.comment)

    @app.get("/v1/traces/{trace_id}")
    def trace(trace_id: str, svc: AgentService = Depends(get_service), principal: Principal = Depends(get_principal)):
        return svc.get_trace(principal, trace_id)

    @app.get("/v1/monitoring/status")
    def monitoring(svc: AgentService = Depends(get_service), principal: Principal = Depends(get_principal)):
        return svc.monitoring_status(principal)

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics(request: Request, svc: AgentService = Depends(get_service),
                x_metrics_token: str | None = Header(default=None), x_api_key: str | None = Header(default=None)):
        """Prometheus exposition. Scrapers authenticate with METRICS_TOKEN; humans with an admin API key."""
        token = os.environ.get("METRICS_TOKEN", "")
        if token and x_metrics_token and hmac.compare_digest(token, x_metrics_token):
            return svc.metrics_text(None)
        try:
            principal = svc.authenticate(x_api_key)
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        return svc.metrics_text(principal)

    return app
