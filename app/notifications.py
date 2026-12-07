"""Уведомления о новых сообщениях и о питомцах, которым нужен уход.

Каналы два. Открытые вкладки сайта получают событие по WebSocket и показывают всплывающее окно.
Браузеры с включёнными уведомлениями получают Web Push (app/push.py) — но только если пользователь
сейчас не смотрит на сайт ни в одной вкладке: тогда он и так видит всплывающее окно.

О сообщениях узнают ученики комнаты и её учитель, кроме автора; администратор, который видит все
комнаты для надзора, уведомлений о чужих переписках не получает. Напоминания о питомцах уходят
в 12:00 и 19:00 по Москве, если уход за день ещё не закончен; в последний день перед побегом текст строже.
"""

import asyncio
import logging
from datetime import date, datetime, time, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from app import chat, pets, push
from app.chat_hub import hub
from app.db import SessionLocal
from app.models import ChatMessage, ChatRoom, Group, Pet, PetReminder, User
from app.timeutil import MOSCOW, utcnow

# (код, время по Москве); каждое напоминание отправляется не раньше своего времени и до следующего
PET_SLOTS = (("midday", time(12, 0)), ("evening", time(19, 0)))
CHECK_EVERY = 60  # секунд между проверками напоминаний
MESSAGE_TTL = 24 * 3600
PET_TTL = 4 * 3600


# ---------- сообщения ----------


def message_recipients(db: DbSession, room: ChatRoom, message: ChatMessage) -> set[int]:
    """Кому сообщить о сообщении: участники комнаты с включённой настройкой, кроме автора и надзирающих админов."""
    teacher_id = chat.room_teacher_id(db, room)
    members = {uid for uid, moderator in chat.participants(db, room).items() if not moderator or uid == teacher_id}
    members.discard(message.author_id)
    if not members:
        return set()
    return set(db.scalars(select(User.id).where(
        User.id.in_(members), User.is_active.is_(True), User.notify_messages.is_(True),
    )))


def message_text(message: ChatMessage) -> str:
    if message.kind == "sticker":
        return "Sticker"
    if message.kind == "image":
        return "Photo"
    return message.text_shown or ""


def room_info(db: DbSession, room: ChatRoom) -> dict:
    """Для всплывающего окна в браузере: у групповой комнаты есть название, у личной заголовок — имя автора."""
    if room.kind == "group":
        group = db.get(Group, room.group_id)
        return {"kind": "group", "title": group.name if group else "Group chat"}
    return {"kind": "direct", "title": None}


def message_payload(room: ChatRoom, title: str | None, message: ChatMessage) -> dict:
    author = message.author
    text = message_text(message)
    if room.kind == "group":
        heading, body = title or "Group chat", f"{author.first_name}: {text}"
    else:
        heading, body = author.full_name, text
    return {
        "type": "message",
        "title": push.shorten(heading, 60),
        "body": push.shorten(body),
        "url": f"/chat/{room.id}",
        "tag": f"room-{room.id}",
    }


def notify_message(db: DbSession, room: ChatRoom, message: ChatMessage, recipients: set[int], title: str | None) -> int:
    """Web Push тем, кто не смотрит на сайт; остальные увидят всплывающее окно из WebSocket."""
    away = recipients - hub.watching()
    if not away or not push.enabled():
        return 0
    payload = message_payload(room, title, message)
    return push.notify(
        db, dict.fromkeys(away, payload), ttl=MESSAGE_TTL, urgency="high", topic=f"room-{room.id}",
    )


# ---------- питомцы ----------


def moscow_now(now: datetime | None = None) -> datetime:
    """now — naive UTC (как в БД); результат — время по Москве."""
    return (now or utcnow()).replace(tzinfo=timezone.utc).astimezone(MOSCOW)


def current_slot(local: datetime) -> str | None:
    """Последнее наступившее напоминание дня или None, если ещё рано."""
    slot = None
    for code, at in PET_SLOTS:
        if local.time() >= at:
            slot = code
    return slot


def _pet_need(status: pets.PetStatus) -> str:
    name = status.pet.name
    if status.hungry and not status.cleaned:
        return f"{name} is hungry and needs cleaning up."
    if status.hungry:
        return f"{name} is hungry."
    return f"{name} needs cleaning up."


def pet_reminder(db: DbSession, user_id: int, day: date) -> dict | None:
    """Текст напоминания или None, если за всеми питомцами сегодня уже ухаживали."""
    waiting = [
        s for s in pets.care_statuses(db, user_id, day)
        if not s.done and s.pet.bought_on < day and s.days_left > 0  # в день покупки уход не обязателен
    ]
    if not waiting:
        return None
    urgent = [s for s in waiting if s.days_left <= 1]
    if len(waiting) == 1:
        name = waiting[0].pet.name
        if urgent:
            title, body = f"{name} may run away!", f"Feed {name} and clean up today, or they will run away."
        else:
            title, body = f"{name} needs you", _pet_need(waiting[0])
    else:
        title = "A pet may run away!" if urgent else "Your pets need care"
        body = " ".join(_pet_need(s) for s in waiting)
    return {
        "type": "pet_reminder",
        "title": push.shorten(title, 60),
        "body": push.shorten(body),
        "url": "/pets",
        "tag": "pets",
        "urgent": bool(urgent),
    }


def _reminder_candidates(db: DbSession, day: date) -> list[int]:
    stmt = (
        select(Pet.student_id).distinct()
        .join(User, User.id == Pet.student_id)
        .where(
            Pet.ran_away_on.is_(None), Pet.bought_on < day,
            User.is_active.is_(True), User.notify_pets.is_(True),
        )
        .order_by(Pet.student_id)
    )
    return list(db.scalars(stmt))


def send_pet_reminders(db: DbSession, now: datetime | None = None) -> int:
    """Отправляет наступившее напоминание тем, кто его ещё не получал сегодня. Возвращает число получателей."""
    local = moscow_now(now)
    slot, day = current_slot(local), local.date()
    if slot is None:
        return 0
    sent = 0
    for user_id in _reminder_candidates(db, day):
        if db.get(PetReminder, (user_id, day, slot)) is not None:
            continue
        payload = pet_reminder(db, user_id, day)
        if payload is None:
            continue
        db.add(PetReminder(user_id=user_id, day=day, slot=slot))
        try:
            db.commit()
        except IntegrityError:  # уже отправлено параллельной проверкой
            db.rollback()
            continue
        hub.send({user_id: payload})
        if user_id not in hub.watching():
            push.notify(db, {user_id: payload}, ttl=PET_TTL, urgency="normal", topic="pets")
        sent += 1
    return sent


def _check_reminders() -> None:
    with SessionLocal() as db:
        send_pet_reminders(db)


async def reminder_loop(interval: int = CHECK_EVERY) -> None:
    """Фоновая задача процесса: раз в минуту проверяет, не пора ли напомнить о питомцах."""
    while True:
        try:
            await run_in_threadpool(_check_reminders)
        except Exception:  # noqa: BLE001 — сбой одной проверки не останавливает напоминания
            logging.exception("Напоминания о питомцах: проверка не удалась")
        await asyncio.sleep(interval)
