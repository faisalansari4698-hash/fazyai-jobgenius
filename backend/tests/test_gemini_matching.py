import pytest
from fastapi.testclient import TestClient

from app import main
from app.gemini_matching import GeminiMatchingError, _parse_assessment


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "JOBGENIUS_SESSION_SECRET",
        "gemini-test-session-secret-with-over-32-characters",
    )
    monkeypatch.setenv("JOBGENIUS_DB_PATH", str(tmp_path / "gemini-test.db"))
    monkeypatch.setenv("APP_ENV", "development")
    with TestClient(main.app) as test_client:
        registration = test_client.post(
            "/api/v1/auth/register",
            json={
                "email": "gemini@example.com",
                "password": "safePass7!",
                "privacy_acknowledged": True,
            },
        )
        assert registration.status_code == 200
        yield test_client


def test_gemini_matching_requires_separate_consent(client, monkeypatch):
    async def fail_if_called(*args, **kwargs):
        pytest.fail("Resume should not be parsed without Gemini consent")

    monkeypatch.setattr(main, "_read_resume", fail_if_called)

    response = client.post(
        "/api/v1/resumes/match/gemini",
        data={
            "job_description": "A software engineer with Python and cloud experience.",
            "privacy_acknowledged": "true",
            "gemini_consent": "false",
        },
        files={"file": ("resume.pdf", b"not parsed", "application/pdf")},
    )

    assert response.status_code == 400
    assert "Consent" in response.json()["detail"]


def test_gemini_matching_returns_ai_and_rule_based_results(client, monkeypatch):
    async def read_resume(_file):
        return "Python developer with 5 years of experience."

    calls = []

    def fake_assessment(**kwargs):
        calls.append(kwargs)
        return {
            "match_score": 82,
            "summary": "Strong Python overlap.",
            "matched_skills": ["Python"],
            "gaps": ["Cloud experience is not clear."],
            "strengths": ["Five years of software experience."],
            "suggestions": ["Clarify relevant cloud work if accurate."],
        }

    monkeypatch.setattr(main, "_read_resume", read_resume)
    monkeypatch.setattr(main, "assess_resume_for_job", fake_assessment)

    response = client.post(
        "/api/v1/resumes/match/gemini",
        data={
            "job_description": "A software engineer with Python and cloud experience.",
            "privacy_acknowledged": "true",
            "gemini_consent": "true",
        },
        files={"file": ("resume.pdf", b"not parsed", "application/pdf")},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["analysis_mode"] == "gemini_assisted"
    assert payload["estimated_ai_match"]["match_score"] == 82
    assert payload["rule_based_match"]["matched_skills"] == ["python"]
    assert len(calls) == 1
    assert calls[0]["user_id"] == 1
    assert calls[0]["resume_text"] == "Python developer with 5 years of experience."


def test_gemini_match_parser_rejects_invalid_scores():
    with pytest.raises(GeminiMatchingError, match="invalid match score"):
        _parse_assessment(
            '{"match_score": 101, "summary": "x", "matched_skills": [], '
            '"gaps": [], "strengths": [], "suggestions": []}'
        )
