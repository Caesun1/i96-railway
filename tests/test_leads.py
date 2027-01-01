"""Lead capture tests. Podio is always mocked — never submit real leads."""
from __future__ import annotations

import os

import pytest

import alerts
import lead_store
import podio_client


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")


def _lead(**overrides):
    data = {
        "name": "Pat Seller",
        "address": "123 Main St, Grand Rapids, MI",
        "phone": "",
        "email": "",
        "condition": "Needs minor work",
        "timeline": "1–2 months | SMS consent: NO",
        "sms_consent": False,
    }
    data.update(overrides)
    return data


@pytest.fixture
def mock_podio_ok(monkeypatch):
    calls = []

    async def fake_post(url, **kwargs):
        calls.append({"url": url, "kwargs": kwargs})
        if url.endswith("/oauth/token"):
            return FakeResponse(200, {"access_token": "tok"})
        return FakeResponse(200, {"item_id": 42})

    monkeypatch.setattr(podio_client, "_post", fake_post)
    return calls


def test_phone_only_accepted(client, mock_podio_ok):
    res = client.post(
        "/api/leads",
        json=_lead(phone="(616) 555-0123", sms_consent=True, timeline="ASAP | SMS consent: YES"),
    )
    assert res.status_code == 201
    body = res.json()
    assert body["received"] is True
    assert "podio" not in body
    stored = lead_store.get_lead(body["id"])
    assert stored["phone"] == "(616) 555-0123"
    assert stored["email"] == ""
    assert stored["podio_status"] == "ok:item_42"

    item_calls = [c for c in mock_podio_ok if "/item/app/" in c["url"]]
    fields = item_calls[0]["kwargs"]["json"]["fields"]
    assert fields["title"] == "Pat Seller"
    assert fields["property-address"] == "123 Main St, Grand Rapids, MI"
    assert fields["seller-phone"] == [{"type": "mobile", "value": "(616) 555-0123"}]
    assert "seller-email" not in fields
    assert fields["stage-of-lead"] == [{"value": 21}]
    assert fields["lead-source"] == [{"value": 9}]


def test_email_only_accepted(client, mock_podio_ok):
    res = client.post("/api/leads", json=_lead(email="pat@example.com"))
    assert res.status_code == 201
    stored = lead_store.get_lead(res.json()["id"])
    assert stored["email"] == "pat@example.com"
    assert stored["phone"] == ""
    item_calls = [c for c in mock_podio_ok if "/item/app/" in c["url"]]
    fields = item_calls[0]["kwargs"]["json"]["fields"]
    assert fields["seller-email"] == [{"type": "other", "value": "pat@example.com"}]
    assert "seller-phone" not in fields


def test_neither_phone_nor_email_rejected(client, mock_podio_ok):
    res = client.post("/api/leads", json=_lead())
    assert res.status_code == 422
    assert lead_store.list_leads() == []
    assert mock_podio_ok == []


def test_phone_without_sms_consent_rejected(client, mock_podio_ok):
    res = client.post("/api/leads", json=_lead(phone="6165550123", sms_consent=False))
    assert res.status_code == 422
    assert lead_store.list_leads() == []


def test_email_only_does_not_require_sms_consent(client, mock_podio_ok):
    res = client.post("/api/leads", json=_lead(email="pat@example.com", sms_consent=False))
    assert res.status_code == 201


def test_name_and_address_still_required(client, mock_podio_ok):
    res = client.post("/api/leads", json=_lead(name="", email="pat@example.com"))
    assert res.status_code == 422
    res = client.post("/api/leads", json=_lead(address="", email="pat@example.com"))
    assert res.status_code == 422


def test_podio_failure_retries_alerts_and_keeps_lead(client, monkeypatch):
    item_attempts = {"n": 0}
    alerts_sent = []

    async def fake_post(url, **kwargs):
        if url.endswith("/oauth/token"):
            return FakeResponse(200, {"access_token": "tok"})
        item_attempts["n"] += 1
        return FakeResponse(500, {"error": "unavailable"})

    def fake_alert(lead, error):
        alerts_sent.append({"id": lead["id"], "error": error, "email": lead.get("email")})
        return "sent:test"

    monkeypatch.setattr(podio_client, "_post", fake_post)
    monkeypatch.setattr(alerts, "send_failure_alert", fake_alert)
    monkeypatch.setattr("api_server.alerts.send_failure_alert", fake_alert)

    res = client.post("/api/leads", json=_lead(email="pat@example.com"))
    assert res.status_code == 201
    assert res.json()["received"] is True

    lead_id = res.json()["id"]
    stored = lead_store.get_lead(lead_id)
    assert stored is not None
    assert stored["email"] == "pat@example.com"
    assert stored["podio_status"].startswith("error:")
    assert stored["podio_attempts"] == 3
    assert item_attempts["n"] == 3
    assert len(alerts_sent) == 1
    assert alerts_sent[0]["id"] == lead_id

    failed = client.get("/api/admin/failed-leads", headers={"X-Admin-Key": "test-admin-key"})
    assert failed.status_code == 200
    ids = [row["id"] for row in failed.json()]
    assert lead_id in ids


def test_podio_retry_then_success(client, monkeypatch):
    item_attempts = {"n": 0}

    async def fake_post(url, **kwargs):
        if url.endswith("/oauth/token"):
            return FakeResponse(200, {"access_token": "tok"})
        item_attempts["n"] += 1
        if item_attempts["n"] < 3:
            return FakeResponse(503, {})
        return FakeResponse(200, {"item_id": 99})

    monkeypatch.setattr(podio_client, "_post", fake_post)
    res = client.post("/api/leads", json=_lead(email="pat@example.com"))
    assert res.status_code == 201
    stored = lead_store.get_lead(res.json()["id"])
    assert stored["podio_status"] == "ok:item_99"
    assert stored["podio_attempts"] == 3
    assert item_attempts["n"] == 3


def test_podio_auth_error_is_retried(client, monkeypatch):
    token_attempts = {"n": 0}

    async def fake_post(url, **kwargs):
        if url.endswith("/oauth/token"):
            token_attempts["n"] += 1
            return FakeResponse(401, {"error": "invalid"})
        raise AssertionError("item create should not run after auth failure")

    monkeypatch.setattr(podio_client, "_post", fake_post)
    monkeypatch.setattr(alerts, "send_failure_alert", lambda lead, error: "sent:test")
    monkeypatch.setattr("api_server.alerts.send_failure_alert", lambda lead, error: "sent:test")

    res = client.post("/api/leads", json=_lead(email="pat@example.com"))
    assert res.status_code == 201
    stored = lead_store.get_lead(res.json()["id"])
    assert stored["podio_status"].startswith("error:")
    assert token_attempts["n"] == 3


def test_admin_auth_requires_header_not_query(client, mock_podio_ok):
    client.post("/api/leads", json=_lead(email="pat@example.com"))

    denied = client.get("/api/admin/failed-leads")
    assert denied.status_code == 401

    query = client.get("/api/admin/failed-leads?admin_key=test-admin-key")
    assert query.status_code == 401

    query2 = client.get("/api/admin/leads?X-Admin-Key=test-admin-key")
    assert query2.status_code == 401

    ok = client.get("/api/admin/leads", headers={"X-Admin-Key": "test-admin-key"})
    assert ok.status_code == 200
    assert len(ok.json()) == 1


def test_admin_resend_failed_lead(client, monkeypatch):
    state = {"fail": True}

    async def fake_post(url, **kwargs):
        if url.endswith("/oauth/token"):
            return FakeResponse(200, {"access_token": "tok"})
        if state["fail"]:
            return FakeResponse(500, {})
        return FakeResponse(200, {"item_id": 7})

    monkeypatch.setattr(podio_client, "_post", fake_post)
    monkeypatch.setattr(alerts, "send_failure_alert", lambda lead, error: "sent:test")
    monkeypatch.setattr("api_server.alerts.send_failure_alert", lambda lead, error: "sent:test")

    created = client.post("/api/leads", json=_lead(email="pat@example.com"))
    lead_id = created.json()["id"]
    assert lead_store.get_lead(lead_id)["podio_status"].startswith("error:")

    state["fail"] = False
    resent = client.post(
        f"/api/admin/leads/{lead_id}/resend",
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert resent.status_code == 200
    assert resent.json()["podio_status"] == "ok:item_7"
    assert lead_store.get_lead(lead_id)["podio_status"] == "ok:item_7"


def test_sqlite_survives_reconnect(client, mock_podio_ok, tmp_path):
    res = client.post("/api/leads", json=_lead(email="pat@example.com"))
    lead_id = res.json()["id"]
    path = lead_store.db_path()
    lead_store.close()
    lead_store.init()
    restored = lead_store.get_lead(lead_id)
    assert restored is not None
    assert restored["email"] == "pat@example.com"
    assert os.path.exists(path)


def test_postgres_backend_selected_when_database_url_set(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/i96")
    assert lead_store._use_postgres() is True
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert lead_store._use_postgres() is False


def test_alert_uses_resend_when_configured(monkeypatch):
    posted = {}

    def fake_httpx_post(url, **kwargs):
        posted["url"] = url
        posted["kwargs"] = kwargs
        return FakeResponse(200, {"id": "email_1"})

    monkeypatch.setenv("ALERT_EMAIL_TO", "owner@example.com")
    monkeypatch.setenv("ALERT_EMAIL_FROM", "alerts@example.com")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.setattr(alerts.httpx, "post", fake_httpx_post)

    status = alerts.send_failure_alert(
        {
            "id": 5,
            "name": "Pat Seller",
            "phone": "",
            "email": "pat@example.com",
            "address": "123 Main",
            "condition": "",
            "timeline": "",
            "podio_status": "error:http:500",
            "podio_attempts": 3,
        },
        "http:500",
    )
    assert status == "sent:resend"
    assert posted["url"] == "https://api.resend.com/emails"
    assert posted["kwargs"]["json"]["to"] == ["owner@example.com"]
    assert "re_test_key" in posted["kwargs"]["headers"]["Authorization"]
