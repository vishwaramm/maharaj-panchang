"""Primary FastAPI application."""

from __future__ import annotations

from fastapi import FastAPI

from astrology.api.v1 import router as astrology_router
from legacy_http import router as legacy_router
from reviewed_calendar import router as calendar_router

app = FastAPI(title="Maharaj Panchang", version="1.0.0")
app.include_router(astrology_router)
app.include_router(legacy_router)
app.include_router(calendar_router)


@app.get("/health")
def health():
    return {"status": "ok"}
