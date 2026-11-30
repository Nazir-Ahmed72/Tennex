"""Liveness check used by the web client and by the README's "is it running" step."""

from __future__ import annotations

from fastapi import APIRouter, Response, status

from app.api.schemas import HealthOut
from app.db.session import check_connection

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health", response_model=HealthOut)
def health(response: Response) -> HealthOut:
    """503 when the database is unreachable, so a monitor sees the failure without parsing the body."""
    database = check_connection()
    if not database:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthOut(status="ok" if database else "degraded", database=database)
