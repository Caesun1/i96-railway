"""Podio Seller Leads writer. Field mapping matches the live app; empty contacts are omitted."""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger("i96.podio")

PODIO_BASE = "https://api.podio.com"
PODIO_APP_ID = "30585648"
# Public OAuth client id already used by the live site. Override with PODIO_CLIENT_ID if needed.
DEFAULT_PODIO_CLIENT_ID = "claude-6i0be2"


class PodioError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def podio_configured() -> bool:
    return all(os.environ.get(k) for k in ("PODIO_CLIENT_SECRET", "PODIO_APP_TOKEN"))


def _timeout() -> float:
    return float(os.environ.get("PODIO_TIMEOUT_SECONDS", "15"))


def _max_attempts() -> int:
    return max(1, int(os.environ.get("PODIO_MAX_ATTEMPTS", "3")))


def _retry_base() -> float:
    return max(0.0, float(os.environ.get("PODIO_RETRY_BASE_SECONDS", "0.5")))


def build_fields(lead: dict) -> dict[str, Any]:
    """Keep the existing Podio external-id mapping. Omit blank phone/email."""
    fields: dict[str, Any] = {
        "title": lead["name"],
        "property-address": lead["address"],
        "stage-of-lead": [{"value": 21}],
        "lead-source": [{"value": 9}],  # 9 = "Website Form"
    }
    phone = (lead.get("phone") or "").strip()
    email = (lead.get("email") or "").strip()
    if phone:
        fields["seller-phone"] = [{"type": "mobile", "value": phone}]
    if email:
        fields["seller-email"] = [{"type": "other", "value": email}]

    notes_parts = []
    if lead.get("condition"):
        notes_parts.append(f"Condition: {lead['condition']}")
    if lead.get("timeline"):
        notes_parts.append(f"Timeline: {lead['timeline']}")
    if notes_parts:
        fields["notes"] = "\n".join(notes_parts)
    return fields


async def _post(url: str, **kwargs) -> httpx.Response:
    async with httpx.AsyncClient(timeout=_timeout()) as client:
        return await client.post(url, **kwargs)


async def push_to_podio(lead: dict) -> str:
    if not podio_configured():
        return "skipped:not_configured"

    client_secret = os.environ["PODIO_CLIENT_SECRET"]
    app_token = os.environ["PODIO_APP_TOKEN"]
    client_id = os.environ.get("PODIO_CLIENT_ID", DEFAULT_PODIO_CLIENT_ID)

    tok = await _post(
        f"{PODIO_BASE}/oauth/token",
        data={
            "grant_type": "app",
            "app_id": PODIO_APP_ID,
            "app_token": app_token,
            "client_id": client_id,
            "client_secret": client_secret,
        },
    )
    if tok.status_code >= 400:
        raise PodioError(f"auth:{tok.status_code}", status_code=tok.status_code)
    try:
        access_token = tok.json()["access_token"]
    except Exception as exc:  # noqa: BLE001
        raise PodioError("auth:invalid_token_response") from exc

    res = await _post(
        f"{PODIO_BASE}/item/app/{PODIO_APP_ID}/",
        headers={"Authorization": f"OAuth2 {access_token}"},
        json={"fields": build_fields(lead)},
    )
    if res.status_code >= 400:
        raise PodioError(f"http:{res.status_code}", status_code=res.status_code)
    item_id = "?"
    try:
        item_id = res.json().get("item_id", "?")
    except Exception:
        pass
    return f"ok:item_{item_id}"


async def push_to_podio_with_retry(lead: dict) -> tuple[str, int, str]:
    """Return (status, attempts, last_error). Never raises."""
    if not podio_configured():
        return "skipped:not_configured", 0, ""

    attempts = 0
    last_error = ""
    max_attempts = _max_attempts()
    base = _retry_base()

    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        try:
            status = await push_to_podio(lead)
            if attempt > 1:
                logger.info(
                    "Podio write succeeded on retry lead=%s attempt=%s status=%s",
                    lead.get("name"),
                    attempt,
                    status,
                )
            return status, attempts, ""
        except PodioError as exc:
            last_error = str(exc)
            logger.warning(
                "Podio write failed lead=%s attempt=%s/%s error=%s",
                lead.get("name"),
                attempt,
                max_attempts,
                last_error,
            )
        except httpx.TimeoutException:
            last_error = "timeout"
            logger.warning(
                "Podio write timed out lead=%s attempt=%s/%s",
                lead.get("name"),
                attempt,
                max_attempts,
            )
        except Exception as exc:  # noqa: BLE001
            last_error = type(exc).__name__
            logger.warning(
                "Podio write failed lead=%s attempt=%s/%s error=%s",
                lead.get("name"),
                attempt,
                max_attempts,
                last_error,
            )

        if attempt < max_attempts:
            delay = base * (2 ** (attempt - 1))
            if delay:
                await asyncio.sleep(delay)

    status = f"error:{last_error}"
    logger.error(
        "Podio write failed after %s attempts lead=%s error=%s",
        attempts,
        lead.get("name"),
        last_error,
    )
    return status, attempts, last_error
