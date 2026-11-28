from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from app.auth.deps import get_current_user, home_for
from app.auth.sessions import COOKIE_NAME, create_session, revoke_session, set_session_cookie
from app.config import settings
from app.db import get_db
from app.models import User
from app.preview_config import PREVIEW_LOGINS
from app.templating import templates

router = APIRouter(prefix="/local-preview")


def local_preview_allowed(request: Request) -> bool:
    return (
        settings.preview_enabled and request.client is not None and request.client.host == "127.0.0.1"
        and request.url.netloc == "127.0.0.1:8010"
    )


def require_local_preview(request: Request) -> None:
    if not local_preview_allowed(request):
        raise HTTPException(404)


templates.env.globals["local_preview_allowed"] = local_preview_allowed


@router.get("", dependencies=[Depends(require_local_preview)])
def preview(user: User | None = Depends(get_current_user)):
    return RedirectResponse(
        home_for(user) if user else "/login", status_code=303, headers={"Cache-Control": "no-store"},
    )


@router.post("/switch", dependencies=[Depends(require_local_preview)])
def switch_preview(request: Request, role: str = Form(""), db: DbSession = Depends(get_db)):
    login = PREVIEW_LOGINS.get(role)
    if login is None:
        raise HTTPException(404)
    user = db.scalar(select(User).where(
        User.login == login, User.role == role, User.is_active.is_(True), User.must_change_password.is_(False),
    ))
    if user is None:
        raise HTTPException(404)
    if token := request.cookies.get(COOKIE_NAME):
        revoke_session(db, token)
    token = create_session(db, user, request.client.host, request.headers.get("user-agent", "")[:300])
    response = RedirectResponse(home_for(user), status_code=303, headers={"Cache-Control": "no-store"})
    set_session_cookie(response, token)
    return response
