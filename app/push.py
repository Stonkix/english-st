"""Web Push: подписки браузеров и отправка уведомлений через push-сервисы (FCM, Mozilla, Apple, WNS).

Подписка привязана к сессии входа: выход, смена пароля и истечение сессии удаляют её каскадом,
поэтому на общем компьютере уведомления прежнего ученика не достаются следующему.
Отправка идёт в отдельном пуле потоков: запрос к push-сервису не задерживает чат и маршруты.
Сервер обращается только к известным push-сервисам — адрес подписки приходит из браузера.
"""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

from app.auth.sessions import token_hash as session_hash
from app.config import settings
from app.db import SessionLocal
from app.models import PushSubscription, User

ENDPOINT_MAX = 1000
_KEY = re.compile(r"[A-Za-z0-9_-]{16,200}={0,2}")
# Домены push-сервисов браузеров: Chrome, Яндекс, Opera, Samsung — FCM; Firefox — Mozilla; Edge — WNS; Safari — Apple
PUSH_HOSTS = ("googleapis.com", "google.com", "mozilla.com", "mozaws.net", "windows.com", "apple.com")
TEXT_MAX = 140  # длина текста уведомления: целиком помещается и на экране блокировки

_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="push")


class PushError(ValueError):
    """Подписка не принята; текст — для пользователя."""


@dataclass(frozen=True)
class Target:
    id: int
    endpoint: str
    p256dh: str
    auth: str


def enabled() -> bool:
    return settings.push_enabled


def public_key() -> str:
    return settings.vapid_public_key.strip() if enabled() else ""


def shorten(text: str, limit: int = TEXT_MAX) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _allowed_endpoint(endpoint: str) -> bool:
    if len(endpoint) > ENDPOINT_MAX:
        return False
    try:
        parts = urlsplit(endpoint)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or port not in (None, 443) or parts.username or parts.password:
        return False
    return any(host == base or host.endswith("." + base) for base in PUSH_HOSTS)


# ---------- подписки ----------


def subscribe(db: DbSession, user: User, session_token: str | None, endpoint: str, p256dh: str, auth: str) -> None:
    """Сохраняет подписку этого браузера за пользователем и текущей сессией (повторный вызов обновляет её)."""
    if not session_token:
        raise PushError("Sign in again to turn on notifications")
    if not _allowed_endpoint(endpoint) or not _KEY.fullmatch(p256dh) or not _KEY.fullmatch(auth):
        raise PushError("This browser sent an unsupported subscription")
    token_hash = session_hash(session_token)
    row = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == endpoint))
    if row is None:
        db.add(PushSubscription(user_id=user.id, session_hash=token_hash, endpoint=endpoint, p256dh=p256dh, auth=auth))
    else:
        row.user_id, row.session_hash, row.p256dh, row.auth = user.id, token_hash, p256dh, auth
    try:
        db.commit()
    except IntegrityError:  # тот же браузер подписался параллельным запросом
        db.rollback()


def unsubscribe(db: DbSession, user: User, endpoint: str) -> None:
    db.execute(delete(PushSubscription).where(PushSubscription.user_id == user.id, PushSubscription.endpoint == endpoint))
    db.commit()


def _targets(db: DbSession, stmt) -> dict[int, list[Target]]:
    result: dict[int, list[Target]] = {}
    for row in db.scalars(stmt):
        result.setdefault(row.user_id, []).append(Target(row.id, row.endpoint, row.p256dh, row.auth))
    return result


def targets(db: DbSession, user_ids) -> dict[int, list[Target]]:
    ids = list(user_ids)
    if not ids:
        return {}
    return _targets(db, select(PushSubscription).where(PushSubscription.user_id.in_(ids)).order_by(PushSubscription.id))


def session_targets(db: DbSession, user: User, session_token: str | None) -> list[Target]:
    if not session_token:
        return []
    stmt = select(PushSubscription).where(
        PushSubscription.user_id == user.id, PushSubscription.session_hash == session_hash(session_token),
    )
    return _targets(db, stmt).get(user.id, [])


# ---------- отправка ----------


@lru_cache(maxsize=1)
def _vapid(private_key: str):
    from py_vapid import Vapid02

    return Vapid02.from_string(private_key=private_key)


def _subject() -> str:
    subject = settings.vapid_subject.strip() or settings.base_url
    return subject if subject.startswith(("mailto:", "https://")) else "mailto:admin@localhost"


def _send(target: Target, body: str, ttl: int, urgency: str, topic: str | None) -> None:
    """Один запрос к push-сервису; ошибки — исключением pywebpush."""
    from pywebpush import webpush

    headers = {"Urgency": urgency}
    if topic:
        headers["Topic"] = topic
    webpush(
        {"endpoint": target.endpoint, "keys": {"p256dh": target.p256dh, "auth": target.auth}},
        data=body,
        vapid_private_key=_vapid(settings.vapid_private_key.strip()),
        vapid_claims={"sub": _subject()},
        ttl=ttl,
        timeout=10,
        headers=headers,
    )


def _forget(target_id: int) -> None:
    with SessionLocal() as db:
        db.execute(delete(PushSubscription).where(PushSubscription.id == target_id))
        db.commit()


def _deliver(target: Target, body: str, ttl: int, urgency: str, topic: str | None) -> None:
    try:
        _send(target, body, ttl, urgency, topic)
    except Exception as exc:  # noqa: BLE001 — сбой одной подписки не мешает остальным
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (404, 410):  # браузер отписался или подписка истекла
            _forget(target.id)
        else:
            logging.warning("Push: не удалось отправить уведомление (%s): %s", status, exc)


def _submit(*args) -> None:
    _executor.submit(_deliver, *args)


def send(
    found: dict[int, list[Target]], payloads: dict[int, dict], *,
    ttl: int = 86400, urgency: str = "normal", topic: str | None = None,
) -> int:
    """Отправляет каждому пользователю его вариант уведомления на все его браузеры. Возвращает число отправок."""
    if not enabled():
        return 0
    count = 0
    for user_id, payload in payloads.items():
        body = json.dumps(payload, ensure_ascii=False)
        for target in found.get(user_id, ()):
            _submit(target, body, ttl, urgency, topic)
            count += 1
    return count


def notify(db: DbSession, payloads: dict[int, dict], **options) -> int:
    if not enabled() or not payloads:
        return 0
    return send(targets(db, payloads), payloads, **options)


def generate_keys() -> tuple[str, str]:
    """Новая пара VAPID: (открытый ключ для браузера, закрытый ключ для сервера), обе в base64url."""
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid02, b64urlencode

    vapid = Vapid02()
    vapid.generate_keys()
    private = b64urlencode(vapid.private_key.private_numbers().private_value.to_bytes(32, "big"))
    public = b64urlencode(vapid.public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
    ))
    return public, private
