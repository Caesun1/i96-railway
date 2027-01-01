#!/usr/bin/env python3
"""
I-96 Home Buyers — Lead capture backend + static site server (Railway-ready).

This single FastAPI app does two things:
  1. Serves the website (index.html, css/, js/, images/) at "/"
  2. Exposes the lead-capture API at /api/leads

Lead handling:
  * Every submission is stored durably BEFORE Podio is contacted.
  * Postgres is used when DATABASE_URL is set; otherwise SQLite at DB_PATH.
  * Podio writes are retried with backoff. The visitor still sees success.
  * If Podio still fails, the owner is alerted by email and the lead stays
    available to list/resend through the authenticated admin API.

See README.md and .env.example for environment variables.
"""
from __future__ import annotations

import hmac
import logging
import os
import re
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator, model_validator

import alerts
import lead_store
from podio_client import podio_configured, push_to_podio_with_retry

HERE = os.path.dirname(os.path.abspath(__file__))

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("i96.api")

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _admin_key_ok(provided: Optional[str]) -> bool:
    expected = os.environ.get("ADMIN_KEY", "")
    if not expected or not provided:
        return False
    if len(provided) != len(expected):
        return False
    return hmac.compare_digest(provided, expected)


def require_admin(x_admin_key: Optional[str]) -> None:
    if not os.environ.get("ADMIN_KEY"):
        raise HTTPException(status_code=503, detail="admin key not configured")
    if not _admin_key_ok(x_admin_key):
        raise HTTPException(status_code=401, detail="unauthorized")


@asynccontextmanager
async def lifespan(app):
    lead_store.init()
    logger.info("Lead store ready backend=%s", lead_store.backend_name())
    yield
    lead_store.close()


app = FastAPI(lifespan=lifespan, title="I-96 Home Buyers")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)


class Lead(BaseModel):
    name: str
    address: str
    phone: str = ""
    email: str = ""
    condition: str = ""
    timeline: str = ""
    sms_consent: bool = False

    @field_validator("name", "address")
    @classmethod
    def not_blank(cls, v):
        if not v or not str(v).strip():
            raise ValueError("required")
        return str(v).strip()

    @field_validator("phone", "email", "condition", "timeline")
    @classmethod
    def strip_optional(cls, v):
        return (v or "").strip()

    @model_validator(mode="after")
    def contact_and_consent(self):
        phone = self.phone
        email = self.email
        if not phone and not email:
            raise ValueError("phone or email is required")
        if phone:
            digits = re.sub(r"\D", "", phone)
            if len(digits) < 10:
                raise ValueError("invalid phone")
            if not self.sms_consent:
                raise ValueError("sms consent is required when a phone number is provided")
        if email and not EMAIL_RE.match(email):
            raise ValueError("invalid email")
        return self


def _public_lead_payload(stored: dict) -> dict:
    return {"id": stored["id"], "received": True}


async def deliver_stored_lead(stored: dict) -> dict:
    """Push a stored lead to Podio, retrying on failure. Alerts on final failure."""
    status, attempts, last_error = await push_to_podio_with_retry(stored)
    alert_status = stored.get("alert_status") or ""

    if status.startswith("error:"):
        logger.error(
            "LEAD PODIO FAILURE lead_id=%s attempts=%s error=%s — lead kept in %s store",
            stored["id"],
            attempts,
            last_error,
            lead_store.backend_name(),
        )
        stored = lead_store.update_lead(
            stored["id"],
            podio_status=status,
            podio_attempts=attempts,
            last_error=last_error,
        ) or stored
        alert_status = alerts.send_failure_alert(stored, last_error)
        stored = lead_store.update_lead(stored["id"], alert_status=alert_status) or stored
        return stored

    updated = lead_store.update_lead(
        stored["id"],
        podio_status=status,
        podio_attempts=attempts,
        last_error="",
        alert_status=alert_status,
    )
    return updated or stored


# --------------------------------------------------------------------------- #
# API routes
# --------------------------------------------------------------------------- #
@app.get("/api/health")
def health():
    return {
        "ok": True,
        "podio_configured": podio_configured(),
        "store": lead_store.backend_name(),
        "alert_configured": alerts.alert_configured(),
    }


@app.post("/api/leads", status_code=201)
async def create_lead(lead: Lead, request: Request):
    visitor = request.headers.get("X-Visitor-Id", "")
    try:
        stored = lead_store.insert_lead(
            {
                "name": lead.name,
                "phone": lead.phone,
                "email": lead.email,
                "address": lead.address,
                "condition": lead.condition,
                "timeline": lead.timeline,
                "visitor_id": visitor,
                "sms_consent": lead.sms_consent,
                "podio_status": "pending",
            }
        )
    except Exception:
        logger.exception("Failed to persist lead before Podio write")
        raise HTTPException(status_code=500, detail="unable to save lead")

    logger.info("Lead stored id=%s backend=%s", stored["id"], lead_store.backend_name())

    try:
        await deliver_stored_lead(stored)
    except Exception:
        # The visitor still gets success: the lead is already durable.
        logger.exception("Unexpected error delivering lead_id=%s to Podio", stored["id"])
        try:
            failed = lead_store.update_lead(
                stored["id"],
                podio_status="error:internal",
                last_error="internal",
            ) or stored
            alert_status = alerts.send_failure_alert(failed, "internal")
            lead_store.update_lead(stored["id"], alert_status=alert_status)
        except Exception:
            logger.exception("Failed to record/alert Podio delivery error for lead_id=%s", stored["id"])

    return _public_lead_payload(stored)


@app.get("/api/leads")
def list_leads(x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key")):
    require_admin(x_admin_key)
    return lead_store.list_leads(failed_only=False)


@app.get("/api/admin/leads")
def admin_list_leads(
    failed: bool = False,
    x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key"),
):
    require_admin(x_admin_key)
    return lead_store.list_leads(failed_only=failed)


@app.get("/api/admin/failed-leads")
def admin_failed_leads(
    x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key"),
):
    require_admin(x_admin_key)
    return lead_store.list_leads(failed_only=True)


@app.post("/api/admin/leads/{lead_id}/resend")
async def admin_resend_lead(
    lead_id: int,
    x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key"),
):
    require_admin(x_admin_key)
    stored = lead_store.get_lead(lead_id)
    if not stored:
        raise HTTPException(status_code=404, detail="lead not found")
    logger.info("Admin resend requested for lead_id=%s", lead_id)
    updated = await deliver_stored_lead(stored)
    return {
        "id": updated["id"],
        "podio_status": updated.get("podio_status"),
        "podio_attempts": updated.get("podio_attempts"),
        "alert_status": updated.get("alert_status"),
        "last_error": updated.get("last_error"),
    }


# --------------------------------------------------------------------------- #
# Static site (mounted LAST so /api/* takes priority)
# --------------------------------------------------------------------------- #
@app.get("/")
def index():
    return FileResponse(os.path.join(HERE, "index.html"))


@app.get("/privacy.html")
def privacy():
    return FileResponse(os.path.join(HERE, "privacy.html"))


@app.get("/terms.html")
def terms():
    return FileResponse(os.path.join(HERE, "terms.html"))


@app.get("/sitemap.xml", response_class=Response)
def sitemap():
    content = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://www.i96homebuyers.com/</loc>
    <changefreq>monthly</changefreq>
    <priority>1.0</priority>
  </url>
</urlset>"""
    return Response(content=content, media_type="application/xml")


@app.get("/robots.txt", response_class=Response)
def robots():
    return FileResponse(os.path.join(HERE, "robots.txt"), media_type="text/plain")


@app.get("/guide.pdf")
def guide():
    return FileResponse(os.path.join(HERE, "guide.pdf"), media_type="application/pdf", filename="I96-Cash-Offer-Guide.pdf")


@app.get("/llms.txt", response_class=Response)
def llmstxt():
    return FileResponse(os.path.join(HERE, "llms.txt"), media_type="text/plain")


app.mount("/", StaticFiles(directory=HERE, html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port)
