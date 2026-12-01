import pytest
from fastapi.testclient import TestClient

from app import main


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBGENIUS_SESSION_SECRET", "test-session-secret-with-more-than-32-characters")
    monkeypatch.setenv("JOBGENIUS_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("APP_ENV", "development")
    with TestClient(main.app) as test_client:
        registration = test_client.post(
            "/api/v1/auth/register",
            json={
                "email": "test@example.com",
                "password": "a-unique-test-password",
                "privacy_acknowledged": True,
            },
        )
        assert registration.status_code == 200
        yield test_client


def test_storage_endpoints_require_authentication(client):
    client.cookies.clear()
    response = client.post(
        "/api/v1/storage/upload-url",
        json={
            "filename": "resume.pdf",
            "content_type": "application/pdf",
        },
    )

    assert response.status_code == 401


def test_upload_url_returns_generated_upload_details(client, monkeypatch):
    expected = {
        "object_key": "resumes/1/resume.pdf",
        "upload_url": "https://storage.example/upload",
        "expires_in_seconds": 300,
    }
    calls = []

    def fake_create_upload_url(**kwargs):
        calls.append(kwargs)
        return expected

    monkeypatch.setattr(main, "create_upload_url", fake_create_upload_url)

    response = client.post(
        "/api/v1/storage/upload-url",
        json={
            "filename": "resume.pdf",
            "content_type": "application/pdf",
        },
    )

    assert response.status_code == 200
    assert response.json() == expected
    assert calls == [
        {
            "user_id": "1",
            "filename": "resume.pdf",
            "content_type": "application/pdf",
        }
    ]


def test_upload_url_rejects_unsupported_content_type(client):
    response = client.post(
        "/api/v1/storage/upload-url",
        json={
            "filename": "resume.txt",
            "content_type": "text/plain",
        },
    )

    assert response.status_code == 422


def test_upload_url_reports_unavailable_storage(client, monkeypatch):
    def fail_create_upload_url(**kwargs):
        raise RuntimeError("Cloudflare R2 is not configured")

    monkeypatch.setattr(main, "create_upload_url", fail_create_upload_url)

    response = client.post(
        "/api/v1/storage/upload-url",
        json={
            "filename": "resume.pdf",
            "content_type": "application/pdf",
        },
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Cloudflare R2 is not configured"


def test_download_url_returns_generated_url(client, monkeypatch):
    monkeypatch.setattr(
        main,
        "create_download_url",
        lambda object_key: "https://storage.example/download",
    )

    response = client.post(
        "/api/v1/storage/download-url",
        json={"object_key": "resumes/1/resume.pdf"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "download_url": "https://storage.example/download"
    }


def test_download_url_rejects_another_users_object(client, monkeypatch):
    monkeypatch.setattr(
        main,
        "create_download_url",
        lambda object_key: pytest.fail("Must not request a URL for another user's object"),
    )

    response = client.post(
        "/api/v1/storage/download-url",
        json={"object_key": "resumes/another-user/resume.pdf"},
    )

    assert response.status_code == 404


def test_download_url_rejects_invalid_object_key(client, monkeypatch):
    def fail_create_download_url(object_key):
        raise ValueError("Invalid resume object key")

    monkeypatch.setattr(main, "create_download_url", fail_create_download_url)

    response = client.post(
        "/api/v1/storage/download-url",
        json={"object_key": "resumes/1/../private.pdf"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid resume object key"


def test_download_url_reports_unavailable_storage(client, monkeypatch):
    def fail_create_download_url(object_key):
        raise RuntimeError("Unable to create resume download URL")

    monkeypatch.setattr(main, "create_download_url", fail_create_download_url)

    response = client.post(
        "/api/v1/storage/download-url",
        json={"object_key": "resumes/1/resume.pdf"},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Unable to create resume download URL"
