from __future__ import annotations

import re
from dataclasses import dataclass


_SKILL_NAMES = (
    "angular",
    "aws",
    "c#",
    "c++",
    "ci/cd",
    "data analysis",
    "django",
    "fastapi",
    "flask",
    "git",
    "java",
    "javascript",
    "kotlin",
    "linux",
    "machine learning",
    "mysql",
    "node.js",
    "numpy",
    "pandas",
    "postgresql",
    "python",
    "react",
    "rest api",
    "sql",
    "typescript",
)
_EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
_YEARS_PATTERN = re.compile(
    r"\b(?P<years>\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b", re.I
)
_METRIC_PATTERN = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|percent|users|clients|hours|days)\b", re.I)
_ACTION_VERBS = re.compile(
    r"\b(?:built|created|delivered|designed|developed|implemented|improved|"
    r"launched|led|managed|optimized|reduced|resolved|scaled)\b",
    re.I,
)
_SECTION_PATTERNS = {
    "summary": re.compile(r"\b(?:professional\s+)?summary\b|\bprofile\b", re.I),
    "skills": re.compile(r"\bskills?\b|\btechnical\s+expertise\b", re.I),
    "experience": re.compile(
        r"\b(?:work\s+)?experience\b|\bemployment\s+history\b", re.I
    ),
    "education": re.compile(r"\beducation\b|\bacademic\s+background\b", re.I),
}


@dataclass(frozen=True)
class ResumeProfile:
    email: str | None
    years_experience: float | None
    skills: list[str]
    sections: list[str]


def analyze_resume(text: str) -> dict[str, object]:
    profile = extract_profile(text)
    checks = {
        "contact": profile.email is not None,
        "summary": "summary" in profile.sections,
        "skills": "skills" in profile.sections or bool(profile.skills),
        "experience": "experience" in profile.sections,
        "education": "education" in profile.sections,
        "action_verbs": bool(_ACTION_VERBS.search(text)),
        "quantified_achievements": bool(_METRIC_PATTERN.search(text)),
    }
    weights = {
        "contact": 15,
        "summary": 10,
        "skills": 15,
        "experience": 20,
        "education": 10,
        "action_verbs": 15,
        "quantified_achievements": 15,
    }
    score = sum(weights[item] for item, passed in checks.items() if passed)

    suggestions = [
        message
        for item, message in (
            ("contact", "Add a professional email address to your resume."),
            ("summary", "Add a concise professional summary near the top."),
            ("skills", "Add a clearly labeled skills section."),
            ("experience", "Add a clearly labeled work experience section."),
            ("education", "Add your education or academic background."),
            (
                "action_verbs",
                "Describe contributions with action verbs such as built, led, or improved.",
            ),
            (
                "quantified_achievements",
                "Quantify impact where possible, for example with percentages, users, or time saved.",
            ),
        )
        if not checks[item]
    ]

    return {
        "analysis_mode": "local_heuristic",
        "estimated_ats_compatibility": {
            "score": score,
            "disclaimer": (
                "This rule-based estimate is not a score from any employer's "
                "proprietary ATS."
            ),
        },
        "profile": {
            "email": profile.email,
            "years_experience": profile.years_experience,
            "skills": profile.skills,
            "sections": profile.sections,
        },
        "suggestions": suggestions,
        "checks": checks,
    }


def match_resume_to_job(resume_text: str, job_description: str) -> dict[str, object]:
    resume_profile = extract_profile(resume_text)
    job_profile = extract_profile(job_description)
    required_skills = job_profile.skills
    resume_skills = set(resume_profile.skills)
    matched_skills = [skill for skill in required_skills if skill in resume_skills]
    missing_skills = [skill for skill in required_skills if skill not in resume_skills]

    score = (
        round(len(matched_skills) / len(required_skills) * 100)
        if required_skills
        else None
    )
    experience_gap = None
    if (
        resume_profile.years_experience is not None
        and job_profile.years_experience is not None
        and resume_profile.years_experience < job_profile.years_experience
    ):
        experience_gap = round(
            job_profile.years_experience - resume_profile.years_experience, 1
        )

    return {
        "analysis_mode": "local_heuristic",
        "estimated_skill_match": {
            "score": score,
            "disclaimer": (
                "This estimate compares recognized skills only; it is not an "
                "employer's ATS score or hiring decision."
            ),
        },
        "matched_skills": matched_skills,
        "missing_skills": missing_skills,
        "experience_gap_years": experience_gap,
        "limitations": (
            []
            if required_skills
            else ["No recognized skills were found in the job description."]
        ),
    }


def prepare_resume_draft(resume_text: str, job_description: str) -> dict[str, object]:
    match = match_resume_to_job(resume_text, job_description)
    profile = extract_profile(resume_text)
    suggestions: list[dict[str, str]] = []

    if "summary" not in profile.sections:
        suggestions.append(
            {
                "title": "Add a targeted professional summary",
                "guidance": (
                    "Write two or three concise sentences that describe your "
                    "verified experience and the work most relevant to this role."
                ),
                "template": (
                    "IT professional with [verified years] of experience in "
                    "[your specialties]. Delivered [verified example of impact]. "
                    "Experienced with [relevant skills you have used]."
                ),
            }
        )

    if not _METRIC_PATTERN.search(resume_text):
        suggestions.append(
            {
                "title": "Make an achievement measurable",
                "guidance": (
                    "Where you can verify it, add the scale or result of one "
                    "achievement. Do not guess or invent numbers."
                ),
                "template": (
                    "[Action you took] [work or process], resulting in "
                    "[verified outcome or amount] over [time period]."
                ),
            }
        )

    if match["matched_skills"]:
        matched_skill_names: list[str] = []
        for skill in match["matched_skills"]:
            resume_match = re.search(re.escape(skill), resume_text, re.IGNORECASE)
            matched_skill_names.append(
                resume_match.group(0) if resume_match else skill
            )
        suggestions.append(
            {
                "title": "Surface skills relevant to this role",
                "guidance": (
                    "These skills were detected in both the resume and job "
                    "description. Keep them prominent only if the resume "
                    "accurately reflects your experience."
                ),
                "template": "Relevant skills: " + ", ".join(matched_skill_names),
            }
        )

    if match["missing_skills"]:
        suggestions.append(
            {
                "title": "Review skills not detected in the resume",
                "guidance": (
                    "Not detected: "
                    + ", ".join(match["missing_skills"])
                    + ". This may be a parsing or wording limitation. Do not "
                    "claim a skill unless you genuinely have that experience."
                ),
            }
        )

    return {
        "draft_text": "\n".join(
            line.rstrip() for line in resume_text.splitlines()
        ).strip(),
        "matched_skills": match["matched_skills"],
        "missing_skills": match["missing_skills"],
        "suggestions": suggestions,
        "notice": (
            "This editable draft contains extracted resume text; suggestions "
            "are generated by simple rules, not AI. Review and tailor it "
            "yourself. Missing skills are not added to your resume, and you "
            "should only include claims that are true."
        ),
    }


def extract_profile(text: str) -> ResumeProfile:
    email_match = _EMAIL_PATTERN.search(text)
    years = _YEARS_PATTERN.search(text)
    sections = [
        section for section, pattern in _SECTION_PATTERNS.items() if pattern.search(text)
    ]
    skills = [
        skill
        for skill in _SKILL_NAMES
        if re.search(
            rf"(?<![A-Za-z0-9]){re.escape(skill)}(?![A-Za-z0-9])",
            text,
            re.I,
        )
    ]
    return ResumeProfile(
        email=email_match.group(0) if email_match else None,
        years_experience=float(years.group("years")) if years else None,
        skills=skills,
        sections=sections,
    )
