import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError

from app.auth import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    clear_session_cookie,
    get_current_admin,
    get_current_user,
    hash_password,
    rate_limit_auth,
    require_same_origin,
    set_session_cookie,
    validate_email,
    verify_password,
)
from app.db import (
    Commission,
    Partner,
    Payout,
    SubscriptionPayment,
    User,
    calculate_commission_cents,
    create_referral_code,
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
from app.gemini_matching import GeminiMatchingError, assess_resume_for_job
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
            "/api/v1/resumes/match/gemini",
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
    password: str = Field(
        min_length=PASSWORD_MIN_LENGTH,
        max_length=PASSWORD_MAX_LENGTH,
    )
    privacy_acknowledged: bool
    referral_code: str | None = Field(default=None, min_length=4, max_length=20)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class UploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=180)
    content_type: str = Field(pattern=r"^(application/pdf|application/vnd\.openxmlformats-officedocument\.wordprocessingml\.document)$")

class DownloadRequest(BaseModel):
    object_key: str = Field(min_length=1, max_length=500)


class PartnerApplicationRequest(BaseModel):
    partner_type: Literal[
        "college", "recruitment_agency", "training_institute", "influencer"
    ]
    organization_name: str = Field(min_length=2, max_length=160)
    contact_name: str = Field(min_length=2, max_length=120)


class PartnerDecisionRequest(BaseModel):
    status: Literal["approved", "rejected"]
    commission_rate: Decimal = Field(ge=15, le=25, max_digits=5, decimal_places=2)


class CommissionRateRequest(BaseModel):
    commission_rate: Decimal = Field(ge=15, le=25, max_digits=5, decimal_places=2)


class SubscriptionPaymentRequest(BaseModel):
    user_id: int = Field(gt=0)
    external_reference: str = Field(min_length=1, max_length=120)
    amount_cents: int = Field(gt=0, le=100_000_000_00)
    currency: Literal["INR"] = "INR"


class PayoutDecisionRequest(BaseModel):
    status: Literal["paid", "rejected"]
    admin_note: str | None = Field(default=None, max_length=500)


def _session_factory(request: Request):
    return request.app.state.session_factory


def _approved_partner(session_factory, user_id: int) -> Partner:
    with session_factory() as session:
        partner = session.scalar(
            select(Partner).where(
                Partner.user_id == user_id,
                Partner.status == "approved",
            )
        )
        if partner is None:
            raise HTTPException(
                status_code=403,
                detail="An approved partner account is required.",
            )
        session.expunge(partner)
        return partner


def _payout_payload(payout: Payout) -> dict:
    return {
        "id": payout.id,
        "amount_cents": payout.amount_cents,
        "status": payout.status,
        "requested_at": payout.requested_at.isoformat(),
        "paid_at": payout.paid_at.isoformat() if payout.paid_at else None,
        "admin_note": payout.admin_note,
    }


def _partner_payload(partner: Partner) -> dict:
    return {
        "id": partner.id,
        "user_id": partner.user_id,
        "partner_type": partner.partner_type,
        "organization_name": partner.organization_name,
        "contact_name": partner.contact_name,
        "status": partner.status,
        "referral_code": partner.referral_code,
        "commission_rate": str(partner.commission_rate),
        "created_at": partner.created_at.isoformat(),
    }


def _role_for_user(user: User) -> str:
    allowed_emails = {
        email.strip().lower()
        for email in os.getenv("JOBGENIUS_ADMIN_EMAILS", "").split(",")
        if email.strip()
    }
    return "admin" if user.email in allowed_emails else user.role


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
            referral_code=payload.referral_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    set_session_cookie(response, user.id)
    return {"email": user.email, "role": _role_for_user(user)}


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
    return {"email": user.email, "role": _role_for_user(user)}


@app.get("/api/v1/auth/me")
def current_account(user: User = Depends(get_current_user)):
    return {"email": user.email, "role": _role_for_user(user)}


@app.post("/api/v1/partners/apply", status_code=201)
def apply_as_partner(
    payload: PartnerApplicationRequest,
    request: Request,
    user: User = Depends(get_current_user),
    _: None = Depends(require_same_origin),
):
    session_factory = _session_factory(request)
    with session_factory() as session:
        existing = session.scalar(select(Partner).where(Partner.user_id == user.id))
        if existing is not None:
            raise HTTPException(
                status_code=409,
                detail="A partner application already exists for this account.",
            )
        partner = Partner(
            user_id=user.id,
            partner_type=payload.partner_type,
            organization_name=payload.organization_name.strip(),
            contact_name=payload.contact_name.strip(),
            status="pending",
            referral_code=create_referral_code(),
            commission_rate=Decimal("15.00"),
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        session.add(partner)
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            raise HTTPException(
                status_code=409,
                detail="Could not create the partner application. Please retry.",
            ) from exc
        session.refresh(partner)
        return _partner_payload(partner)


@app.get("/api/v1/partners/me")
def partner_dashboard(
    request: Request,
    user: User = Depends(get_current_user),
):
    session_factory = _session_factory(request)
    with session_factory() as session:
        partner = session.scalar(select(Partner).where(Partner.user_id == user.id))
        if partner is None:
            raise HTTPException(status_code=404, detail="No partner application found.")
        if partner.status != "approved":
            return {**_partner_payload(partner), "referral_link": None}

        referred_users = session.scalars(
            select(User)
            .where(User.referred_by_partner_id == partner.id)
            .order_by(User.created_at.desc())
            .limit(100)
        ).all()
        referrals = []
        for referred_user in referred_users:
            payment_count = session.scalar(
                select(func.count(SubscriptionPayment.id)).where(
                    SubscriptionPayment.user_id == referred_user.id
                )
            ) or 0
            earnings = session.scalar(
                select(func.coalesce(func.sum(Commission.amount_cents), 0))
                .join(
                    SubscriptionPayment,
                    Commission.payment_id == SubscriptionPayment.id,
                )
                .where(
                    Commission.partner_id == partner.id,
                    SubscriptionPayment.user_id == referred_user.id,
                )
            ) or 0
            referrals.append(
                {
                    "registered_at": referred_user.created_at.isoformat(),
                    "paid_subscriptions": payment_count,
                    "earnings_cents": int(earnings),
                }
            )

        totals = session.execute(
            select(
                func.coalesce(func.sum(Commission.amount_cents), 0),
                func.coalesce(
                    func.sum(
                        case(
                            (Commission.status == "paid", Commission.amount_cents),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                (Commission.status == "accrued")
                                & Commission.payout_id.is_(None),
                                Commission.amount_cents,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                (Commission.status == "accrued")
                                & Commission.payout_id.is_not(None),
                                Commission.amount_cents,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ),
            ).where(Commission.partner_id == partner.id)
        ).one()
        registration_count = session.scalar(
            select(func.count(User.id)).where(
                User.referred_by_partner_id == partner.id
            )
        ) or 0
        payment_count = session.scalar(
            select(func.count(Commission.id)).where(
                Commission.partner_id == partner.id
            )
        ) or 0
        payouts = session.scalars(
            select(Payout)
            .where(Payout.partner_id == partner.id)
            .order_by(Payout.requested_at.desc())
        ).all()
        base_url = str(request.base_url).rstrip("/")
        return {
            **_partner_payload(partner),
            "referral_link": f"{base_url}/?ref={partner.referral_code}",
            "registrations": int(registration_count),
            "paid_subscriptions": int(payment_count),
            "earnings_cents": int(totals[0]),
            "paid_earnings_cents": int(totals[1]),
            "available_earnings_cents": int(totals[2]),
            "in_payout_cents": int(totals[3]),
            "referrals": referrals,
            "payouts": [_payout_payload(payout) for payout in payouts],
        }


@app.post("/api/v1/partners/payouts", status_code=201)
def request_partner_payout(
    request: Request,
    user: User = Depends(get_current_user),
    _: None = Depends(require_same_origin),
):
    session_factory = _session_factory(request)
    with session_factory() as session:
        partner = session.scalar(
            select(Partner).where(
                Partner.user_id == user.id,
                Partner.status == "approved",
            )
        )
        if partner is None:
            raise HTTPException(
                status_code=403,
                detail="An approved partner account is required.",
            )
        commissions = session.scalars(
            select(Commission)
            .where(
                Commission.partner_id == partner.id,
                Commission.status == "accrued",
                Commission.payout_id.is_(None),
            )
            .with_for_update()
        ).all()
        amount_cents = sum(commission.amount_cents for commission in commissions)
        if amount_cents <= 0:
            raise HTTPException(
                status_code=409,
                detail="There are no available earnings to request.",
            )
        payout = Payout(
            partner_id=partner.id,
            amount_cents=amount_cents,
            status="requested",
            requested_at=datetime.now(timezone.utc),
        )
        session.add(payout)
        session.flush()
        for commission in commissions:
            commission.payout_id = payout.id
        session.commit()
        session.refresh(payout)
        return _payout_payload(payout)


@app.get("/api/v1/admin/partners")
def admin_list_partners(
    request: Request,
    status: Literal["pending", "approved", "rejected"] | None = None,
    _: User = Depends(get_current_admin),
):
    with _session_factory(request)() as session:
        query = select(Partner).order_by(Partner.created_at.desc())
        if status:
            query = query.where(Partner.status == status)
        partners = session.scalars(query).all()
        results = []
        for partner in partners:
            registrations = session.scalar(
                select(func.count(User.id)).where(
                    User.referred_by_partner_id == partner.id
                )
            ) or 0
            paid_subscriptions = session.scalar(
                select(func.count(Commission.id)).where(
                    Commission.partner_id == partner.id
                )
            ) or 0
            earnings = session.scalar(
                select(func.coalesce(func.sum(Commission.amount_cents), 0)).where(
                    Commission.partner_id == partner.id
                )
            ) or 0
            results.append(
                {
                    **_partner_payload(partner),
                    "email": session.get(User, partner.user_id).email,
                    "registrations": int(registrations),
                    "paid_subscriptions": int(paid_subscriptions),
                    "earnings_cents": int(earnings),
                }
            )
        return {"partners": results}


@app.patch("/api/v1/admin/partners/{partner_id}")
def admin_decide_partner(
    partner_id: int,
    payload: PartnerDecisionRequest,
    request: Request,
    _: User = Depends(get_current_admin),
    __: None = Depends(require_same_origin),
):
    with _session_factory(request)() as session:
        partner = session.get(Partner, partner_id)
        if partner is None:
            raise HTTPException(status_code=404, detail="Partner not found.")
        if partner.status != "pending":
            raise HTTPException(
                status_code=409,
                detail="Only pending partner applications can be reviewed.",
            )
        partner.status = payload.status
        partner.commission_rate = payload.commission_rate
        partner.updated_at = datetime.now(timezone.utc)
        owner = session.get(User, partner.user_id)
        owner.role = "partner" if payload.status == "approved" else "user"
        session.commit()
        session.refresh(partner)
        return _partner_payload(partner)


@app.patch("/api/v1/admin/partners/{partner_id}/commission-rate")
def admin_update_commission_rate(
    partner_id: int,
    payload: CommissionRateRequest,
    request: Request,
    _: User = Depends(get_current_admin),
    __: None = Depends(require_same_origin),
):
    with _session_factory(request)() as session:
        partner = session.get(Partner, partner_id)
        if partner is None:
            raise HTTPException(status_code=404, detail="Partner not found.")
        if partner.status != "approved":
            raise HTTPException(
                status_code=409,
                detail="Commission rates can only be changed for approved partners.",
            )
        partner.commission_rate = payload.commission_rate
        partner.updated_at = datetime.now(timezone.utc)
        session.commit()
        session.refresh(partner)
        return _partner_payload(partner)


@app.get("/api/v1/admin/referrals")
def admin_list_referrals(
    request: Request,
    _: User = Depends(get_current_admin),
):
    with _session_factory(request)() as session:
        records = session.execute(
            select(User, Partner)
            .join(Partner, User.referred_by_partner_id == Partner.id)
            .order_by(User.created_at.desc())
            .limit(500)
        ).all()
        return {
            "referrals": [
                {
                    "user_id": referred_user.id,
                    "email": referred_user.email,
                    "partner": partner.organization_name,
                    "referral_code": partner.referral_code,
                    "registered_at": referred_user.created_at.isoformat(),
                }
                for referred_user, partner in records
            ]
        }


@app.get("/api/v1/admin/commissions")
def admin_list_commissions(
    request: Request,
    _: User = Depends(get_current_admin),
):
    with _session_factory(request)() as session:
        records = session.execute(
            select(Commission, Partner, SubscriptionPayment)
            .join(Partner, Commission.partner_id == Partner.id)
            .join(SubscriptionPayment, Commission.payment_id == SubscriptionPayment.id)
            .order_by(Commission.created_at.desc())
            .limit(100)
        ).all()
        return {
            "commissions": [
                {
                    "id": commission.id,
                    "partner": partner.organization_name,
                    "referral_code": partner.referral_code,
                    "payment_reference": payment.external_reference,
                    "rate": str(commission.rate),
                    "amount_cents": commission.amount_cents,
                    "status": commission.status,
                    "created_at": commission.created_at.isoformat(),
                }
                for commission, partner, payment in records
            ]
        }


@app.post("/api/v1/admin/subscription-payments", status_code=201)
def admin_record_subscription_payment(
    payload: SubscriptionPaymentRequest,
    request: Request,
    _: User = Depends(get_current_admin),
    __: None = Depends(require_same_origin),
):
    now = datetime.now(timezone.utc)
    with _session_factory(request)() as session:
        user = session.get(User, payload.user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="User not found.")
        if session.scalar(
            select(SubscriptionPayment).where(
                SubscriptionPayment.external_reference
                == payload.external_reference.strip()
            )
        ):
            raise HTTPException(
                status_code=409,
                detail="This payment reference has already been recorded.",
            )
        payment = SubscriptionPayment(
            user_id=user.id,
            external_reference=payload.external_reference.strip(),
            amount_cents=payload.amount_cents,
            currency=payload.currency,
            paid_at=now,
        )
        session.add(payment)
        session.flush()
        partner = session.get(Partner, user.referred_by_partner_id)
        commission = None
        if partner is not None and partner.status == "approved":
            commission = Commission(
                partner_id=partner.id,
                payment_id=payment.id,
                rate=partner.commission_rate,
                amount_cents=calculate_commission_cents(
                    payload.amount_cents, partner.commission_rate
                ),
                status="accrued",
                created_at=now,
            )
            session.add(commission)
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            raise HTTPException(
                status_code=409,
                detail="This payment reference has already been recorded.",
            ) from exc
        return {
            "payment_id": payment.id,
            "user_id": user.id,
            "commission_cents": commission.amount_cents if commission else 0,
        }


@app.get("/api/v1/admin/payouts")
def admin_list_payouts(
    request: Request,
    status: Literal["requested", "paid", "rejected"] | None = None,
    _: User = Depends(get_current_admin),
):
    with _session_factory(request)() as session:
        query = (
            select(Payout, Partner, User)
            .join(Partner, Payout.partner_id == Partner.id)
            .join(User, Partner.user_id == User.id)
            .order_by(Payout.requested_at.desc())
        )
        if status:
            query = query.where(Payout.status == status)
        records = session.execute(query).all()
        return {
            "payouts": [
                {
                    **_payout_payload(payout),
                    "partner": partner.organization_name,
                    "email": owner.email,
                }
                for payout, partner, owner in records
            ]
        }


@app.patch("/api/v1/admin/payouts/{payout_id}")
def admin_decide_payout(
    payout_id: int,
    payload: PayoutDecisionRequest,
    request: Request,
    _: User = Depends(get_current_admin),
    __: None = Depends(require_same_origin),
):
    with _session_factory(request)() as session:
        payout = session.get(Payout, payout_id)
        if payout is None:
            raise HTTPException(status_code=404, detail="Payout not found.")
        if payout.status != "requested":
            raise HTTPException(
                status_code=409,
                detail="Only requested payouts can be reviewed.",
            )
        payout.status = payload.status
        payout.admin_note = payload.admin_note.strip() if payload.admin_note else None
        if payload.status == "paid":
            payout.paid_at = datetime.now(timezone.utc)
            session.query(Commission).filter(
                Commission.payout_id == payout.id
            ).update(
                {Commission.status: "paid"},
                synchronize_session=False,
            )
        else:
            session.query(Commission).filter(
                Commission.payout_id == payout.id
            ).update(
                {Commission.payout_id: None},
                synchronize_session=False,
            )
        session.commit()
        session.refresh(payout)
        return _payout_payload(payout)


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


@app.post("/api/v1/resumes/match/gemini")
async def gemini_match_uploaded_resume(
    job_description: str = Form(min_length=30, max_length=20_000),
    file: UploadFile = File(...),
    privacy_acknowledged: bool = Form(...),
    gemini_consent: bool = Form(...),
    user: User = Depends(get_current_user),
    _: None = Depends(require_same_origin),
):
    if not privacy_acknowledged:
        raise HTTPException(status_code=400, detail="Confirm the privacy notice.")
    if not gemini_consent:
        raise HTTPException(
            status_code=400,
            detail="Consent to send resume text and the job description to Google Gemini.",
        )
    resume_text = await _read_resume(file)
    local_match = match_resume_to_job(resume_text, job_description)
    try:
        assessment = await asyncio.to_thread(
            assess_resume_for_job,
            user_id=user.id,
            resume_text=resume_text,
            job_description=job_description,
        )
    except GeminiMatchingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    return {
        "analysis_mode": "gemini_assisted",
        "estimated_ai_match": assessment,
        "rule_based_match": local_match,
        "disclaimer": (
            "Gemini's score is an estimate based on the submitted resume and job "
            "description. It is not an employer's ATS score, hiring probability, "
            "or hiring decision. Verify every suggestion and claim."
        ),
    }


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
