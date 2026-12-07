"""Уведомления: подписка браузера на Web Push, проверочное уведомление и настройки в профиле."""

import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DbSession

from app import push
from app.auth.deps import require_user
from app.auth.sessions import COOKIE_NAME
from app.db import get_db
from app.models import User

router = APIRouter()

_JSON_PATH = re.compile(r"/notifications/(subscribe|unsubscribe|test)")
NOT_CONFIGURED = "Notifications aren’t set up on this server yet"


class SubscriptionKeys(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=200)


class SubscriptionIn(BaseModel):
    endpoint: str = Field(max_length=push.ENDPOINT_MAX)
    keys: SubscriptionKeys


class EndpointIn(BaseModel):
    endpoint: str = Field(max_length=push.ENDPOINT_MAX)


def is_json_path(path: str) -> bool:
    """Адреса, которые зовёт app.js: ошибки там — JSON (см. main.py)."""
    return _JSON_PATH.fullmatch(path) is not None


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


@router.post("/notifications/subscribe")
def subscribe(body: SubscriptionIn, request: Request, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    if not push.enabled():
        return _error(503, NOT_CONFIGURED)
    try:
        push.subscribe(db, user, request.cookies.get(COOKIE_NAME), body.endpoint, body.keys.p256dh, body.keys.auth)
    except push.PushError as exc:
        return _error(400, str(exc))
    return {"ok": True}


@router.post("/notifications/unsubscribe")
def unsubscribe(body: EndpointIn, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    push.unsubscribe(db, user, body.endpoint)
    return {"ok": True}


@router.post("/notifications/test")
def test(request: Request, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    """Проверка на этом устройстве: уведомление уходит только подпискам текущей сессии."""
    if not push.enabled():
        return _error(503, NOT_CONFIGURED)
    found = push.session_targets(db, user, request.cookies.get(COOKIE_NAME))
    if not found:
        return _error(404, "Turn on notifications on this device first")
    payload = {
        "type": "test", "title": "English ST", "body": "Notifications work on this device.",
        "url": "/profile#notifications", "tag": "test",
    }
    sent = push.send({user.id: found}, {user.id: payload}, ttl=600, urgency="high")
    return {"sent": sent}


@router.post("/profile/notifications")
def settings(
    messages: str = Form(""), pet_care: str = Form(""),
    user: User = Depends(require_user), db: DbSession = Depends(get_db),
):
    user.notify_messages, user.notify_pets = messages == "1", pet_care == "1"
    db.commit()
    return RedirectResponse("/profile?notifications=saved#notifications", status_code=303)
