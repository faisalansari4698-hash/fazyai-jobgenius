import pytest
from fastapi.testclient import TestClient

from app import auth, main

TEST_PASSWORD = "safePass7!"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "JOBGENIUS_SESSION_SECRET",
        "test-session-secret-with-more-than-32-characters",
    )
    monkeypatch.setenv("JOBGENIUS_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("APP_ENV", "development")
    auth._attempts.clear()
    with TestClient(main.app) as test_client:
        registration = test_client.post(
            "/api/v1/auth/register",
            json={
                "email": "lifecycle@example.com",
                "password": TEST_PASSWORD,
                "privacy_acknowledged": True,
            },
        )
        assert registration.status_code == 200
        auth._attempts.clear()
        yield test_client
    auth._attempts.clear()


def test_account_can_login_logout_and_be_deleted(client):
    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": "lifecycle@example.com",
            "password": TEST_PASSWORD,
        },
    )

    assert login.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 200

    logout = client.post("/api/v1/auth/logout")

    assert logout.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401

    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": "lifecycle@example.com",
            "password": TEST_PASSWORD,
        },
    )
    assert login.status_code == 200

    deletion = client.delete("/api/v1/auth/account")

    assert deletion.status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.post(
        "/api/v1/auth/login",
        json={
            "email": "lifecycle@example.com",
            "password": TEST_PASSWORD,
        },
    ).status_code == 401


@pytest.mark.parametrize(
    ("password", "expected_status"),
    [
        ("abcde", 422),
        ("abcdef", 200),
        ("abcdefghijklmno", 200),
        ("abcdefghijklmnop", 422),
    ],
)
def test_registration_accepts_passwords_from_six_through_fifteen_characters(
    client,
    password,
    expected_status,
):
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": f"length-{len(password)}-{expected_status}@example.com",
            "password": password,
            "privacy_acknowledged": True,
        },
    )

    assert response.status_code == expected_status


def test_authentication_attempts_are_limited(client):
    for _ in range(10):
        response = client.post(
            "/api/v1/auth/login",
            json={"email": "unknown@example.com", "password": "wrong-password"},
        )
        assert response.status_code == 401

    limited = client.post(
        "/api/v1/auth/login",
        json={"email": "unknown@example.com", "password": "wrong-password"},
    )

    assert limited.status_code == 429


def test_draft_rejects_oversized_request_body(client):
    response = client.post(
        "/api/v1/resumes/draft",
        content=b"",
        headers={"content-length": str(main.MAX_UPLOAD_REQUEST_BYTES + 1)},
    )

    assert response.status_code == 413
