"""Authentication and profile endpoints."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, status

from ..config import settings
from ..database import get_supabase
from ..dependencies import CurrentUser
from ..schemas import (
    ForgotPasswordRequest,
    LoginRequest,
    MessageResponse,
    ResetPasswordRequest,
    SignupRequest,
    TokenResponse,
    UserOut,
    UserUpdate,
)
from ..security import (
    create_access_token,
    create_password_reset_token,
    hash_password,
    hash_password_reset_token,
    verify_password,
)
from ..services.email import (
    EmailDeliveryError,
    EmailNotConfigured,
    send_password_reset_email,
)
from ..utils import first_or_none

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["Authentication"])

_USER_COLUMNS = "id,name,phone,email,location,role,created_at"

_FORGOT_MESSAGE = (
    "If an account with that email exists, a password reset link has been sent. "
    "Please check your inbox and spam folder."
)


def _token_response(user: UserOut) -> TokenResponse:
    token, expires_in = create_access_token(user.id)
    return TokenResponse(access_token=token, expires_in=expires_in, user=user)


def _parse_timestamp(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@router.post(
    "/signup",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account",
)
def signup(payload: SignupRequest) -> TokenResponse:
    supabase = get_supabase()

    existing = (
        supabase.table("users").select("id").eq("phone", payload.phone).limit(1).execute()
    )
    if existing.data:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this phone number already exists.",
        )

    if payload.email:
        existing_email = (
            supabase.table("users")
            .select("id")
            .eq("email", payload.email)
            .limit(1)
            .execute()
        )
        if existing_email.data:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email address already exists.",
            )

    row = {
        "name": payload.name,
        "phone": payload.phone,
        "email": payload.email,
        "password_hash": hash_password(payload.password),
        "location": payload.location,
        "role": payload.role,
    }
    inserted = supabase.table("users").insert(row).execute()
    created = first_or_none(inserted.data)
    if created is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Account could not be created. Please try again.",
        )

    user = UserOut.model_validate(created)
    return _token_response(user)


@router.post("/login", response_model=TokenResponse, summary="Log in with phone and password")
def login(payload: LoginRequest) -> TokenResponse:
    supabase = get_supabase()

    response = (
        supabase.table("users")
        .select(f"{_USER_COLUMNS},password_hash")
        .eq("phone", payload.phone)
        .limit(1)
        .execute()
    )
    row = first_or_none(response.data)
    if row is None or not verify_password(payload.password, row.get("password_hash") or ""):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid phone number or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return _token_response(UserOut.model_validate(row))


@router.post(
    "/forgot-password",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Email a password reset link via Gmail",
)
def forgot_password(payload: ForgotPasswordRequest) -> MessageResponse:
    if settings.is_production and not settings.gmail_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Password reset email is not configured. Please contact the administrator.",
        )

    supabase = get_supabase()
    response = (
        supabase.table("users")
        .select("id,name,email")
        .eq("email", payload.email)
        .limit(1)
        .execute()
    )
    user_row = first_or_none(response.data)
    if user_row is None:
        # Never reveal whether an email address belongs to an account.
        return MessageResponse(message=_FORGOT_MESSAGE)

    token, token_hash = create_password_reset_token()
    expires_at = datetime.now(timezone.utc) + timedelta(
        minutes=settings.password_reset_expire_minutes
    )

    # Only the newest link stays valid, and only its SHA-256 hash is stored.
    supabase.table("password_reset_tokens").delete().eq(
        "user_id", user_row["id"]
    ).execute()
    supabase.table("password_reset_tokens").insert(
        {
            "user_id": user_row["id"],
            "token_hash": token_hash,
            "expires_at": expires_at.isoformat(),
        }
    ).execute()

    reset_url = f"{settings.reset_base_url}/?reset_token={quote(token)}"
    try:
        send_password_reset_email(
            to_email=user_row.get("email") or payload.email,
            name=user_row.get("name") or "",
            reset_url=reset_url,
            expires_minutes=settings.password_reset_expire_minutes,
        )
    except EmailNotConfigured:
        if settings.is_production:
            supabase.table("password_reset_tokens").delete().eq(
                "user_id", user_row["id"]
            ).execute()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Password reset email is not configured. Please contact the administrator.",
            )
        # Local development without Gmail credentials: print the link to the
        # server console so the flow can still be tested.
        logger.warning(
            "Gmail SMTP is not configured (set GMAIL_USER and GMAIL_APP_PASSWORD). "
            "Password reset link for %s: %s",
            user_row.get("email") or payload.email,
            reset_url,
        )
    except EmailDeliveryError as exc:
        supabase.table("password_reset_tokens").delete().eq(
            "user_id", user_row["id"]
        ).execute()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    return MessageResponse(message=_FORGOT_MESSAGE)


@router.post(
    "/reset-password",
    response_model=MessageResponse,
    summary="Set a new password using a reset token",
)
def reset_password(payload: ResetPasswordRequest) -> MessageResponse:
    supabase = get_supabase()
    token_hash = hash_password_reset_token(payload.token.strip())
    response = (
        supabase.table("password_reset_tokens")
        .select("id,user_id,expires_at,used_at")
        .eq("token_hash", token_hash)
        .limit(1)
        .execute()
    )
    token_row = first_or_none(response.data)
    now = datetime.now(timezone.utc)
    expires_at = _parse_timestamp(token_row.get("expires_at")) if token_row else None
    if (
        token_row is None
        or token_row.get("used_at") is not None
        or expires_at is None
        or expires_at <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "This password reset link is invalid or has expired. "
                "Please request a new one."
            ),
        )

    updated = (
        supabase.table("users")
        .update({"password_hash": hash_password(payload.new_password)})
        .eq("id", token_row["user_id"])
        .execute()
    )
    if not updated.data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This account no longer exists.",
        )

    # Single-use: mark this token as used and drop any older/other tokens.
    supabase.table("password_reset_tokens").update(
        {"used_at": now.isoformat()}
    ).eq("id", token_row["id"]).execute()
    supabase.table("password_reset_tokens").delete().eq(
        "user_id", token_row["user_id"]
    ).neq("id", token_row["id"]).execute()

    return MessageResponse(
        message="Your password has been reset. You can now log in with your new password."
    )


@router.get("/me", response_model=UserOut, summary="Current user profile")
def me(user: CurrentUser) -> UserOut:
    return user


@router.patch("/me", response_model=UserOut, summary="Update current user profile")
def update_me(payload: UserUpdate, user: CurrentUser) -> UserOut:
    changes = payload.model_dump(exclude_none=True, exclude_unset=True)
    if not changes:
        return user

    supabase = get_supabase()
    if "email" in changes:
        taken = (
            supabase.table("users")
            .select("id")
            .eq("email", changes["email"])
            .neq("id", user.id)
            .limit(1)
            .execute()
        )
        if taken.data:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email address already exists.",
            )

    response = supabase.table("users").update(changes).eq("id", user.id).execute()
    updated = first_or_none(response.data)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User account not found."
        )
    return UserOut.model_validate(updated)
