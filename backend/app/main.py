import os
from contextlib import asynccontextmanager
from pathlib import Path

from datetime import datetime, timezone

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.auth import (
    clear_session_cookie,
    get_current_user,
    hash_password,
    rate_limit_auth,
    require_same_origin,
    set_session_cookie,
    validate_email,
    verify_password,
)
from app.db import (
    User,
    create_database_engine,
    create_schema,
    create_session_factory,
    delete_user,
    get_user_by_email,
    register_user,
)
from app.resume_analysis import (
    analyze_resume,
    match_resume_to_job,
    prepare_resume_draft,
)
from app.resume_parser import ResumeParseError, extract_resume_text
from app.storage import create_upload_url, create_download_url

MAX_RESUME_SIZE_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_REQUEST_BYTES = MAX_RESUME_SIZE_BYTES + 100_000


@asynccontextmanager
async def lifespan(application: FastAPI):
    session_secret = os.getenv("JOBGENIUS_SESSION_SECRET", "")
    if len(session_secret) < 32:
        raise RuntimeError(
            "JOBGENIUS_SESSION_SECRET must be set to at least 32 characters."
        )
    if os.getenv("APP_ENV") == "production" and not os.getenv("DATABASE_URL"):
        raise RuntimeError("DATABASE_URL must be configured for production.")

    engine = create_database_engine()
    create_schema(engine)
    application.state.engine = engine
    application.state.session_factory = create_session_factory(engine)
    try:
        yield
    finally:
        engine.dispose()


app = FastAPI(title="JobGenius AI API", version="0.2.0", lifespan=lifespan)


class UploadRequestTooLarge(Exception):
    pass


class UploadBodyLimitMiddleware:
    def __init__(self, application, max_bytes: int):
        self.application = application
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        upload_paths = {
            "/api/v1/resumes/analyze",
            "/api/v1/resumes/match",
            "/api/v1/resumes/draft",
        }
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"] not in upload_paths
        ):
            await self.application(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        content_length = headers.get(b"content-length")
        if content_length:
            try:
                declared_size = int(content_length)
            except ValueError:
                response = JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid Content-Length header."},
                )
                await response(scope, receive, send)
                return
            if declared_size > self.max_bytes:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Resume uploads must be 10 MB or smaller."},
                )
                await response(scope, receive, send)
                return

        received_bytes = 0
        response_started = False

        async def limited_receive():
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > self.max_bytes:
                    raise UploadRequestTooLarge
            return message

        async def tracked_send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.application(scope, limited_receive, tracked_send)
        except UploadRequestTooLarge:
            if response_started:
                return
            response = JSONResponse(
                status_code=413,
                content={"detail": "Resume uploads must be 10 MB or smaller."},
            )
            await response(scope, receive, send)


app.add_middleware(UploadBodyLimitMiddleware, max_bytes=MAX_UPLOAD_REQUEST_BYTES)


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=128)
    privacy_acknowledged: bool


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class UploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=180)
    content_type: str = Field(pattern=r"^(application/pdf|application/vnd\.openxmlformats-officedocument\.wordprocessingml\.document)$")

class DownloadRequest(BaseModel):
    object_key: str = Field(min_length=1, max_length=500)


def _session_factory(request: Request):
    return request.app.state.session_factory


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "jobgenius-ai-api"}


@app.get("/api/v1")
def api_root():
    return {"name": "JobGenius AI", "api_version": "v1"}


@app.post("/api/v1/auth/register")
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    _: None = Depends(require_same_origin),
):
    rate_limit_auth(request)
    if not payload.privacy_acknowledged:
        raise HTTPException(
            status_code=400,
            detail="Acknowledge the privacy notice to create an account.",
        )
    try:
        email = validate_email(payload.email)
        password_hash = hash_password(payload.password)
        user = register_user(
            _session_factory(request),
            email=email,
            password_hash=password_hash,
            privacy_accepted_at=datetime.now(timezone.utc),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    set_session_cookie(response, user.id)
    return {"email": user.email}


@app.post("/api/v1/auth/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    _: None = Depends(require_same_origin),
):
    rate_limit_auth(request)
    try:
        email = validate_email(payload.email)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid email or password.") from exc

    user = get_user_by_email(_session_factory(request), email)
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    set_session_cookie(response, user.id)
    return {"email": user.email}


@app.get("/api/v1/auth/me")
def current_account(user: User = Depends(get_current_user)):
    return {"email": user.email}


@app.post("/api/v1/auth/logout")
def logout(
    response: Response,
    _: None = Depends(require_same_origin),
    user: User = Depends(get_current_user),
):
    clear_session_cookie(response)
    return {"signed_out": True}


@app.delete("/api/v1/auth/account", status_code=204)
def remove_account(
    request: Request,
    response: Response,
    _: None = Depends(require_same_origin),
    user: User = Depends(get_current_user),
):
    delete_user(_session_factory(request), user.id)
    clear_session_cookie(response)
    response.status_code = 204
    return response


async def _read_resume(file: UploadFile) -> str:
    content = await file.read(MAX_RESUME_SIZE_BYTES + 1)
    if len(content) > MAX_RESUME_SIZE_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Resume files must be 10 MB or smaller.",
        )
    try:
        return extract_resume_text(
            filename=file.filename or "",
            content_type=file.content_type or "",
            content=content,
        )
    except ResumeParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/v1/resumes/analyze")
async def analyze_uploaded_resume(
    file: UploadFile = File(...),
    privacy_acknowledged: bool = Form(...),
    _: User = Depends(get_current_user),
    __: None = Depends(require_same_origin),
):
    if not privacy_acknowledged:
        raise HTTPException(status_code=400, detail="Confirm the privacy notice.")
    resume_text = await _read_resume(file)
    return analyze_resume(resume_text)


@app.post("/api/v1/resumes/match")
async def match_uploaded_resume(
    job_description: str = Form(min_length=30, max_length=20_000),
    file: UploadFile = File(...),
    privacy_acknowledged: bool = Form(...),
    _: User = Depends(get_current_user),
    __: None = Depends(require_same_origin),
):
    if not privacy_acknowledged:
        raise HTTPException(status_code=400, detail="Confirm the privacy notice.")
    resume_text = await _read_resume(file)
    return match_resume_to_job(resume_text, job_description)


@app.post("/api/v1/resumes/draft")
async def create_resume_draft(
    job_description: str = Form(min_length=30, max_length=20_000),
    file: UploadFile = File(...),
    privacy_acknowledged: bool = Form(...),
    _: User = Depends(get_current_user),
    __: None = Depends(require_same_origin),
):
    if not privacy_acknowledged:
        raise HTTPException(status_code=400, detail="Confirm the privacy notice.")
    resume_text = await _read_resume(file)
    return prepare_resume_draft(resume_text, job_description)


@app.post("/api/v1/storage/upload-url")
def upload_url(
    payload: UploadRequest,
    user: User = Depends(get_current_user),
    _: None = Depends(require_same_origin),
):
    try:
        return create_upload_url(
            user_id=str(user.id),
            filename=payload.filename,
            content_type=payload.content_type,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.post("/api/v1/storage/download-url")
def download_url(
    payload: DownloadRequest,
    user: User = Depends(get_current_user),
    _: None = Depends(require_same_origin),
):
    if not payload.object_key.startswith(f"resumes/{user.id}/"):
        raise HTTPException(status_code=404, detail="Resume not found.")
    try:
        return {"download_url": create_download_url(payload.object_key)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


_WEB_DIRECTORY = Path(__file__).parent / "static"
app.mount("/", StaticFiles(directory=_WEB_DIRECTORY, html=True), name="web")
