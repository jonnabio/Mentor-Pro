"""Tutor-only application for the production `tutor` service (T033, ADR-031).

Serves only the tutor page, its static files and /api/tutor/*: no student, practice or development
routes (T060 adds read-only practice results under /api/tutor/practice). Production runs it in its own container, published on the server's 127.0.0.1:8081 and reached by
SSH tunnel; the student service never holds the tutor token.

Fails closed at startup: MENTOR_PRO_TUTOR_TOKEN must have at least 32 characters, and
MENTOR_PRO_TUTOR_ALLOWED_HOSTS must be a non-empty list of exact IP addresses (the compose bridge
gateway). Uvicorn runs with forwarded headers disabled, so the client address is always the TCP peer.

    python -m app.tutor_main          # what the tutor service runs
"""

from __future__ import annotations

import ipaddress
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.main import BASELINE_VERSION, STATIC_DIR, SUBJECTS, ApiError
from app.practice.tutor_dashboard import Dashboard, build_dashboard_router
from app.practice.tutor_coverage import CoverageReport, build_coverage_router
from app.practice.tutor_results import PracticeResults, build_practice_results_router
from app.practice.tutor_review import ReviewQueue, build_reports_router, build_review_router
from app.writing.migrations import SchemaMigrationRequired
from app.writing import progress
from app.writing.routes import WritingService
from app.writing.tutor import build_tutor_router
from curriculum import catalog, db

MIN_SERVICE_TOKEN = 32
PORT = 8000
EX_CONFIG = 78  # sysexits.h: configuration error; the exit code of a refused start
# Forwarded headers off: X-Forwarded-For can never change the client address the tutor check reads.
UVICORN_OPTIONS = {"host": "0.0.0.0", "port": PORT, "proxy_headers": False, "server_header": False}


class TutorConfigurationError(ValueError):
    """The tutor service is misconfigured; it refuses to start (never falls back to an open setting)."""


def parse_allowed_hosts(value: str | None) -> frozenset[str]:
    """Exact IP addresses, comma-separated. No ranges, names, wildcards or empty lists."""
    entries = [e.strip() for e in (value or "").split(",") if e.strip()]
    if not entries:
        raise TutorConfigurationError("MENTOR_PRO_TUTOR_ALLOWED_HOSTS is empty")
    hosts = set()
    for entry in entries:
        try:
            address = ipaddress.ip_address(entry)
        except ValueError:
            raise TutorConfigurationError(f"not an exact IP address: {entry!r}") from None
        if address.is_unspecified or address.is_multicast or (address.version == 4 and entry.endswith(".255")):
            raise TutorConfigurationError(f"not a single host address: {entry!r}")
        hosts.add(str(address))
    return frozenset(hosts)


def create_tutor_app(database_url: str | None = None, token: str | None = None,
                     allowed_hosts: str | None = None) -> FastAPI:
    token = token if token is not None else (db.setting("MENTOR_PRO_TUTOR_TOKEN") or "")
    if len(token) < MIN_SERVICE_TOKEN:
        raise TutorConfigurationError(f"MENTOR_PRO_TUTOR_TOKEN must have at least {MIN_SERVICE_TOKEN} characters")
    hosts = parse_allowed_hosts(allowed_hosts if allowed_hosts is not None
                                else db.setting("MENTOR_PRO_TUTOR_ALLOWED_HOSTS"))
    service = WritingService(lambda: database_url or db.database_url())
    review_queue = ReviewQueue(lambda: database_url or db.database_url(), BASELINE_VERSION, SUBJECTS,
                               catalog.open_catalog)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        service.check_schema()  # T036: refuse to start on an unmigrated writing schema
        try:  # T068: Question Bank schema (review `comment` column) at startup, independent of student practice
            review_queue.ensure_schema()
        except (psycopg.OperationalError, db.ConfigurationError):
            pass  # unreachable database: left to the first request, like check_schema; ensure_schema retries then
        yield

    app = FastAPI(title="Mentor Pro tutor", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.writing = service
    app.state.review_queue = review_queue

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"error": exc.code, "message_es": exc.message_es})

    # Only reached after the tutor check passed: the database is down or not configured.
    @app.exception_handler(psycopg.OperationalError)
    @app.exception_handler(db.ConfigurationError)
    async def database_unavailable(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse(status_code=503, content={
            "error": "database_unavailable", "message_es": "La base de datos no está disponible. Intentá más tarde."})

    @app.exception_handler(SchemaMigrationRequired)
    async def schema_migration_required(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse(status_code=503, content={
            "error": "schema_migration_required", "message_es": "El servicio está en mantenimiento."})

    from app import administration
    app.include_router(administration.router(lambda: database_url or db.database_url(), ApiError, token, hosts))
    app.include_router(build_tutor_router(service, ApiError, token, hosts))
    # T060: read-only practice results and Question Bank analytics (GET only, same tutor check).
    app.include_router(build_practice_results_router(
        PracticeResults(lambda: database_url or db.database_url()), ApiError, token, hosts, SUBJECTS))
    # T068: question review (pending queue and verdicts) through the existing individual review; tutor only.
    app.include_router(build_review_router(review_queue, ApiError, token, hosts))
    # T072: student question reports (list and resolve: retain or quarantine); tutor only.
    app.include_router(build_reports_router(lambda: database_url or db.database_url(), ApiError, token, hosts))
    # T069: quiz-size coverage per subject (read-only; the real composer decides availability).
    app.include_router(build_coverage_router(
        CoverageReport(lambda: database_url or db.database_url(), BASELINE_VERSION, SUBJECTS, catalog.open_catalog),
        ApiError, token, hosts))

    # T075 (ADR-043): progress, target date and bank cover; the only write is queuing an open request.
    app.include_router(build_dashboard_router(
        Dashboard(lambda: database_url or db.database_url(), BASELINE_VERSION, SUBJECTS, catalog.open_catalog,
                  lambda: progress.summary(*service.get().progress_inputs())),
        ApiError, token, hosts))

    @app.get("/tutor", include_in_schema=False)
    def tutor_page(request: Request) -> FileResponse:
        if (request.client.host if request.client else "") not in hosts:
            raise ApiError(403, "tutor_only", "Acceso solo para el tutor.")
        return FileResponse(STATIC_DIR / "tutor.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


if __name__ == "__main__":
    import uvicorn

    try:
        tutor_app = create_tutor_app()
        tutor_app.state.writing.check_schema()
    except TutorConfigurationError as exc:  # never prints the token itself
        print(f"tutor configuration rejected: {exc}", file=sys.stderr)
        raise SystemExit(EX_CONFIG) from None
    except SchemaMigrationRequired as exc:
        print(f"tutor start refused: {exc}", file=sys.stderr)
        raise SystemExit(EX_CONFIG) from None
    uvicorn.run(tutor_app, **UVICORN_OPTIONS)
