import os
import sys

import pytest
from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "leads.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ADMIN_KEY", "test-admin-key")
    monkeypatch.setenv("PODIO_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("PODIO_APP_TOKEN", "test-app-token")
    monkeypatch.setenv("PODIO_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("PODIO_RETRY_BASE_SECONDS", "0")
    monkeypatch.setenv("ALERT_EMAIL_TO", "owner@example.com")
    monkeypatch.setenv("ALERT_EMAIL_FROM", "alerts@example.com")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.delenv("SMTP_HOST", raising=False)

    import lead_store
    import api_server

    lead_store.init()
    with TestClient(api_server.app) as test_client:
        yield test_client
    lead_store.close()
