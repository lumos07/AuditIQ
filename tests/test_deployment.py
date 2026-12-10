from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest

from main import app, settings


@pytest.fixture
def hosted(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "database_url", None)
    monkeypatch.setattr(settings, "require_access_password", True)
    monkeypatch.setattr(settings, "access_password", SecretStr("test-password"))
    monkeypatch.setattr(settings, "billing_ledger_path", tmp_path / "mounted" / "billing.sqlite3")
    with TestClient(app, base_url="https://auditiq.example") as client:
        yield client


def test_hosted_ready_is_public_but_application_and_job_endpoints_are_protected(hosted):
    assert settings.billing_ledger_path.is_file()
    assert hosted.get("/ready").json() == {"status": "ready"}
    for path in ("/app/", "/health", "/jobs", "/match-result/example", "/knowledge-base", "/docs"):
        response = hosted.get(path)
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"].startswith("Basic")
    response = hosted.get("/app/", auth=("auditiq", "test-password"))
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert hosted.get("/jobs", auth=("auditiq", "incorrect")).status_code == 401


def test_authenticated_cross_origin_changes_are_rejected(hosted):
    auth = ("auditiq", "test-password")
    for origin in ("https://elsewhere.example", "null"):
        response = hosted.delete("/jobs/example", headers={"Origin": origin}, auth=auth)
        assert response.status_code == 403
    response = hosted.delete("/jobs/example", headers={"Origin": "https://auditiq.example"}, auth=auth)
    assert response.status_code == 404


def test_only_configured_vercel_origin_can_change_data(hosted, monkeypatch):
    monkeypatch.setattr(settings, "frontend_origin", "https://auditiq.vercel.app")
    endpoint = "/jobs/example"
    origin = {"Origin": "https://auditiq.vercel.app"}
    auth = ("auditiq", "test-password")

    assert hosted.delete(endpoint, headers=origin).status_code == 401
    assert hosted.delete(endpoint, headers=origin, auth=auth).status_code == 404
    for unrelated_origin in ("https://auditiq.vercel.app.example", "http://auditiq.vercel.app"):
        assert hosted.delete(endpoint, headers={"Origin": unrelated_origin}, auth=auth).status_code == 403


def test_hosted_mode_fails_startup_without_password(monkeypatch):
    monkeypatch.setattr(settings, "require_access_password", True)
    monkeypatch.setattr(settings, "access_password", None)
    with pytest.raises(RuntimeError, match="ACCESS_PASSWORD"):
        with TestClient(app):
            pass
