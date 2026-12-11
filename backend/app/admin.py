from __future__ import annotations

import hmac
from pathlib import Path

from fastapi import FastAPI
from sqladmin import Admin, ModelView
from sqladmin.authentication import AuthenticationBackend
from sqlalchemy import inspect
from starlette.requests import Request

from app.config import Settings
from app.models import (
    AuthSession,
    DriveSession,
    Issue,
    IssueEdit,
    Recording,
    RecordingReview,
    RefreshToken,
    Transcript,
    User,
)

_TEMPLATES = Path(__file__).resolve().parent / "templates"


def _columns(model: type) -> list[str]:
    return [column.key for column in inspect(model).columns]


class AdminAuth(AuthenticationBackend):
    """조회 화면 전용 코드가 맞을 때만 세션을 연다. 코드 원문은 세션에 넣지 않는다."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(
            secret_key=settings.jwt_secret,
            https_only=settings.cookie_secure,
            same_site="lax",
            max_age=60 * 60 * 8,
        )
        self.code = settings.admin_ui_code

    async def login(self, request: Request) -> bool:
        form = await request.form()
        given = str(form.get("username") or form.get("password") or "").strip()
        expected = self.code
        if not expected or not given:
            return False
        if not hmac.compare_digest(given.encode(), expected.encode()):
            return False
        request.session["admin_ui"] = True
        return True

    async def logout(self, request: Request) -> bool:
        request.session.clear()
        return True

    async def authenticate(self, request: Request) -> bool:
        return bool(self.code) and request.session.get("admin_ui") is True


class ReadOnlyView(ModelView):
    """조회와 CSV 보내기만 연다. 이 화면에서 행을 만들거나 고치거나 지우지 않는다."""

    can_create = False
    can_edit = False
    can_delete = False
    can_import = False
    page_size = 50


class UserAdmin(ReadOnlyView, model=User):
    name = "사용자"
    name_plural = "사용자"
    category = "계정"
    column_list = ["display_name", "role", "is_active", "created_at"]
    column_details_list = _columns(User)
    column_default_sort = ("created_at", True)


class AuthSessionAdmin(ReadOnlyView, model=AuthSession):
    name = "로그인 세션"
    name_plural = "로그인 세션"
    category = "계정"
    column_list = ["user_id", "created_at", "last_used_at", "expires_at", "revoked_at"]
    column_details_list = _columns(AuthSession)
    column_default_sort = ("created_at", True)


class RefreshTokenAdmin(ReadOnlyView, model=RefreshToken):
    name = "갱신 토큰"
    name_plural = "갱신 토큰"
    category = "계정"
    column_list = ["session_id", "expires_at", "used_at", "created_at"]
    column_details_list = _columns(RefreshToken)
    column_default_sort = ("created_at", True)


class DriveSessionAdmin(ReadOnlyView, model=DriveSession):
    name = "운행 회차"
    name_plural = "운행 회차"
    category = "운행"
    column_list = ["user_id", "number", "started_at", "ended_at"]
    column_details_list = _columns(DriveSession)
    column_default_sort = ("started_at", True)


class RecordingAdmin(ReadOnlyView, model=Recording):
    name = "녹음"
    name_plural = "녹음"
    category = "녹음"
    column_list = ["user_id", "recorded_at", "duration_sec", "drive_session_id", "location_status"]
    column_details_list = _columns(Recording)
    column_default_sort = ("recorded_at", True)


class TranscriptAdmin(ReadOnlyView, model=Transcript):
    name = "전사"
    name_plural = "전사"
    category = "녹음"
    column_list = ["recording_id", "stt_provider", "corrected_text"]
    column_details_list = _columns(Transcript)


class ReviewAdmin(ReadOnlyView, model=RecordingReview):
    name = "검토"
    name_plural = "검토"
    category = "녹음"
    column_list = ["recording_id", "title", "status", "updated_at"]
    column_details_list = _columns(RecordingReview)
    column_default_sort = ("updated_at", True)


class IssueAdmin(ReadOnlyView, model=Issue):
    name = "이슈"
    name_plural = "이슈"
    category = "이슈"
    column_list = ["recording_id", "status", "vehicle_number", "occurred_on", "trashed_at", "created_at"]
    column_details_list = _columns(Issue)
    column_default_sort = ("created_at", True)


class IssueEditAdmin(ReadOnlyView, model=IssueEdit):
    name = "이슈 수정"
    name_plural = "이슈 수정"
    category = "이슈"
    column_list = ["issue_id", "field", "ai_value", "final_value", "edited_by", "created_at"]
    column_details_list = _columns(IssueEdit)
    column_default_sort = ("created_at", True)


def mount_admin(app: FastAPI) -> None:
    settings: Settings = app.state.settings
    admin = Admin(
        app,
        engine=app.state.engine,
        title="주행 이슈 DB",
        base_url="/yayoadmin",
        templates_dir=str(_TEMPLATES),
        authentication_backend=AdminAuth(settings),
    )
    for view in (
        UserAdmin,
        AuthSessionAdmin,
        RefreshTokenAdmin,
        DriveSessionAdmin,
        RecordingAdmin,
        TranscriptAdmin,
        ReviewAdmin,
        IssueAdmin,
        IssueEditAdmin,
    ):
        admin.add_view(view)
