"""Чат: комнаты, права, сообщения, история, непрочитанные, лимит частоты (§8.6). Без HTTP — его делают маршруты.

Комнаты создаются сами: одна на группу и одна на ученика («ученик ↔ учитель его группы»).
Участники считаются по текущему составу: исключённый из группы или отключённый ученик сразу теряет доступ.
"""

import re
import threading
import time
from collections import Counter, defaultdict, deque
from datetime import timezone
from enum import StrEnum

from sqlalchemy import and_, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession, selectinload

from app.images import delete_media
from app.models import ChatMessage, ChatPin, ChatReaction, ChatReadMark, ChatRoom, Group, User
from app.profanity import clean_text, load_filter
from app.templating import avatar_url
from app.timeutil import MOSCOW, utcnow

TEXT_MAX = 1000
PAGE_SIZE = 50
# Fluent Emoji (Flat), MIT: app/static/stickers. Имя — файл без .svg, подпись — для экранного диктора
STICKERS = {
    "thumbs_up": "Nice", "heart": "Heart", "smile": "Smile", "laugh": "Laughing", "star": "Excited",
    "party": "Hooray", "clap": "Applause", "fire": "Fire", "hundred": "Top score", "trophy": "Trophy",
    "ok": "Done", "books": "Studying", "rocket": "Rocket", "thinking": "Thinking", "wave": "Hello", "cat": "Cat",
    "sun": "Sun", "sad": "Sad",
}

EMPTY_TEXT = "Type a message"
TOO_LONG = f"Messages must be at most {TEXT_MAX} characters"
TOO_FAST = "Too many messages. Wait a moment and try again."
NO_ACCESS = "You don’t have access to this chat"

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_MANY_NEWLINES = re.compile(r"\n{3,}")


class ChatError(Exception):
    """Сообщение не принято; текст — для ученика."""


# ---------- лимит частоты ----------


class RateLimiter:
    """Не чаще 1 сообщения в секунду и 20 в минуту на пользователя. Память процесса (он один)."""

    def __init__(self, per_second: int = 1, per_minute: int = 20):
        self.per_second, self.per_minute = per_second, per_minute
        self._hits: dict[int, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, user_id: int, now: float | None = None) -> bool:
        """Засчитывает сообщение; False — лимит превышен (тогда не засчитывается)."""
        now = time.monotonic() if now is None else now
        with self._lock:
            hits = self._hits.setdefault(user_id, deque())
            while hits and now - hits[0] >= 60:
                hits.popleft()
            last_second = sum(1 for t in hits if now - t < 1)
            if last_second >= self.per_second or len(hits) >= self.per_minute:
                return False
            hits.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def check_rate(user: User) -> None:
    if not limiter.hit(user.id):
        raise ChatError(TOO_FAST)


# ---------- комнаты и права ----------


def _get_or_create(db: DbSession, kind: str, **target) -> ChatRoom:
    stmt = select(ChatRoom).filter_by(**target)
    room = db.scalar(stmt)
    if room is not None:
        return room
    db.add(ChatRoom(kind=kind, **target))
    try:
        db.commit()
    except IntegrityError:  # создали параллельным запросом
        db.rollback()
    return db.scalars(stmt).one()


def group_room(db: DbSession, group_id: int) -> ChatRoom:
    return _get_or_create(db, "group", group_id=group_id)


def direct_room(db: DbSession, student_id: int) -> ChatRoom:
    return _get_or_create(db, "direct", student_id=student_id)


def room_teacher_id(db: DbSession, room: ChatRoom) -> int | None:
    """Учитель комнаты: учитель группы (для личной — текущей группы ученика)."""
    group_id = room.group_id
    if room.kind == "direct":
        student = db.get(User, room.student_id)
        group_id = student.group_id if student is not None else None
    group = db.get(Group, group_id) if group_id is not None else None
    return group.teacher_id if group is not None else None


def can_access(db: DbSession, user: User, room: ChatRoom) -> bool:
    if user.role == "admin":
        return True
    if user.role == "student":
        if user.group_id is None:
            return False
        return room.group_id == user.group_id if room.kind == "group" else room.student_id == user.id
    return room_teacher_id(db, room) == user.id


def can_moderate(db: DbSession, user: User, room: ChatRoom) -> bool:
    """Удалять любые сообщения и видеть исходный текст: учитель комнаты и админ."""
    return user.role == "admin" or (user.role == "teacher" and room_teacher_id(db, room) == user.id)


def participants(db: DbSession, room: ChatRoom) -> dict[int, bool]:
    """Кому рассылать сообщения комнаты: id пользователя → модератор ли он."""
    result: dict[int, bool] = {}
    if room.kind == "group":
        students = db.scalars(select(User.id).where(User.group_id == room.group_id, User.is_active.is_(True)))
        result.update(dict.fromkeys(students, False))
    else:
        student = db.get(User, room.student_id)
        if student is not None and student.is_active and student.group_id is not None:
            result[student.id] = False
    teacher_id = room_teacher_id(db, room)
    if teacher_id is not None:
        result[teacher_id] = True
    admins = db.scalars(select(User.id).where(User.role == "admin", User.is_active.is_(True)))
    result.update(dict.fromkeys(admins, True))
    return result


def rooms_for(db: DbSession, user: User) -> list[ChatRoom]:
    """Доступные комнаты, в которых уже есть сообщения."""
    stmt = select(ChatRoom).where(select(ChatMessage.id).where(ChatMessage.room_id == ChatRoom.id).exists())
    if user.role == "student":
        if user.group_id is None:
            return []
        stmt = stmt.where((ChatRoom.group_id == user.group_id) | (ChatRoom.student_id == user.id))
    if user.role == "teacher":
        groups = select(Group.id).where(Group.teacher_id == user.id)
        students = select(User.id).where(User.group_id.in_(groups), User.role == "student", User.is_active.is_(True))
        stmt = stmt.where(ChatRoom.group_id.in_(groups) | ChatRoom.student_id.in_(students))
    return list(db.scalars(stmt))


def room_title(db: DbSession, room: ChatRoom, viewer: User) -> str:
    if room.kind == "group":
        return db.get(Group, room.group_id).name
    if viewer.role == "student":
        teacher_id = room_teacher_id(db, room)
        teacher = db.get(User, teacher_id) if teacher_id else None
        return teacher.full_name if teacher else "Teacher"
    return db.get(User, room.student_id).full_name


def room_avatar_user(db: DbSession, room: ChatRoom, viewer: User) -> User | None:
    """Чьё фото показать у личной комнаты (у комнаты группы фото нет)."""
    if room.kind == "group":
        return None
    if viewer.role == "student":
        teacher_id = room_teacher_id(db, room)
        return db.get(User, teacher_id) if teacher_id else None
    return db.get(User, room.student_id)


# ---------- сообщения ----------


def _clean_input(text: str) -> str:
    text = _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " "))
    return _MANY_NEWLINES.sub("\n\n", text).strip()


def post_text(
    db: DbSession, user: User, room: ChatRoom, text: str, *,
    client_id: str | None = None, reply_to_id: int | None = None,
) -> ChatMessage:
    text = _clean_input(text)
    if not text:
        raise ChatError(EMPTY_TEXT)
    if len(text) > TEXT_MAX:
        raise ChatError(TOO_LONG)
    check_rate(user)
    shown, filtered = clean_text(text, load_filter(db))
    return _save(db, ChatMessage(
        room_id=room.id, author_id=user.id, kind="text", client_id=client_id, reply_to_id=reply_to_id,
        text_original=text, text_shown=shown, was_filtered=filtered,
    ))


def post_sticker(
    db: DbSession, user: User, room: ChatRoom, sticker: str, *,
    client_id: str | None = None, reply_to_id: int | None = None,
) -> ChatMessage:
    if sticker not in STICKERS:
        raise ChatError("Sticker not found")
    check_rate(user)
    return _save(db, ChatMessage(
        room_id=room.id, author_id=user.id, kind="sticker", sticker=sticker,
        client_id=client_id, reply_to_id=reply_to_id,
    ))


def post_image(db: DbSession, user: User, room: ChatRoom, rel: str, *, reply_to_id: int | None = None) -> ChatMessage:
    """rel — уже сохранённая картинка (images.save_chat_image); лимит частоты проверяют до её обработки."""
    return _save(db, ChatMessage(room_id=room.id, author_id=user.id, kind="image", image=rel, reply_to_id=reply_to_id))


def _save(db: DbSession, message: ChatMessage) -> ChatMessage:
    db.add(message)
    db.commit()
    db.refresh(message)
    mark_read(db, message.author_id, message.room_id, message.id)  # своё сообщение прочитано
    return message


def can_delete(user: User, message: ChatMessage, moderator: bool) -> bool:
    return message.deleted_at is None and (moderator or message.author_id == user.id)


def can_view_deleted_content(message: ChatMessage, moderator: bool) -> bool:
    return moderator and message.author.role == "student"


def delete_message(db: DbSession, user: User, message: ChatMessage, moderator: bool) -> bool:
    """Скрывает сообщение. Вложения учеников сохраняются для модерации."""
    if not can_delete(user, message, moderator):
        return False
    message.deleted_at, message.deleted_by = utcnow(), user.id
    image = None
    if message.image and not can_view_deleted_content(message, moderator=True):
        image, message.image = message.image, None
    db.execute(delete(ChatReaction).where(ChatReaction.message_id == message.id))
    db.commit()
    if image:
        delete_media(image)
    return True


class ReactionKind(StrEnum):
    HEART = "heart"
    LIKE = "like"
    LAUGH = "laugh"
    WOW = "wow"
    SAD = "sad"
    FIRE = "fire"


REACTIONS = {
    ReactionKind.HEART: ("❤️", "Heart"),
    ReactionKind.LIKE: ("👍", "Thumbs up"),
    ReactionKind.LAUGH: ("😂", "Laughing"),
    ReactionKind.WOW: ("😮", "Surprised"),
    ReactionKind.SAD: ("😢", "Sad"),
    ReactionKind.FIRE: ("🔥", "Fire"),
}


def set_reaction(db: DbSession, message_id: int, user_id: int, kind: ReactionKind | None) -> bool:
    reaction = db.get(ChatReaction, (message_id, user_id))
    if kind == (reaction.kind if reaction is not None else None):
        return False
    if reaction is None:
        db.add(ChatReaction(message_id=message_id, user_id=user_id, kind=kind))
    elif kind is None:
        db.delete(reaction)
    else:
        reaction.kind = kind
    db.commit()
    return True


def reaction_users(db: DbSession, room_id: int, first_id: int, last_id: int) -> dict[int, dict[int, str]]:
    stmt = (
        select(ChatReaction.message_id, ChatReaction.user_id, ChatReaction.kind)
        .join(ChatMessage, ChatMessage.id == ChatReaction.message_id)
        .where(
            ChatMessage.room_id == room_id,
            ChatMessage.deleted_at.is_(None),
            ChatReaction.message_id.between(first_id, last_id),
        )
    )
    users = defaultdict(dict)
    for message_id, user_id, kind in db.execute(stmt):
        users[message_id][user_id] = kind
    return users


def reaction_state(users: dict[int, str], viewer_id: int) -> dict:
    return {"counts": dict(Counter(users.values())), "mine": users.get(viewer_id)}


def history(db: DbSession, room: ChatRoom, before: int | None = None, after: int | None = None) -> list[ChatMessage]:
    """По возрастанию id: последние PAGE_SIZE (до before) или первые PAGE_SIZE после after (догрузка после обрыва)."""
    stmt = select(ChatMessage).where(ChatMessage.room_id == room.id).options(
        selectinload(ChatMessage.reply_to).selectinload(ChatMessage.author),
    )
    if after is not None:
        rows = db.scalars(stmt.where(ChatMessage.id > after).order_by(ChatMessage.id).limit(PAGE_SIZE)).all()
        return list(rows)
    if before is not None:
        stmt = stmt.where(ChatMessage.id < before)
    rows = db.scalars(stmt.order_by(ChatMessage.id.desc()).limit(PAGE_SIZE)).all()
    return list(reversed(rows))


def message_url(rel: str) -> str:
    return f"/media/{rel}"


def serialize(message: ChatMessage, moderator: bool) -> dict:
    """Сообщение для браузера. Исходный текст отфильтрованного — только модератору."""
    author = message.author
    local = message.created_at.replace(tzinfo=timezone.utc).astimezone(MOSCOW)
    data = {
        "id": message.id,
        "room_id": message.room_id,
        "author": {
            "id": author.id,
            "name": author.full_name,
            "initials": (author.first_name[:1] + author.last_name[:1]).upper(),
            "avatar": avatar_url(author),
            "teacher": author.role != "student",
        },
        "kind": message.kind,
        "time": local.strftime("%H:%M"),
        "day": local.date().isoformat(),
        "deleted": message.deleted_at is not None,
    }
    if data["deleted"] and not can_view_deleted_content(message, moderator):
        return data
    original = message.reply_to
    if not data["deleted"] and original is not None and original.room_id == message.room_id:
        deleted = original.deleted_at is not None
        text = {"image": "Photo", "sticker": "Sticker"}.get(original.kind, (original.text_shown or "")[:150])
        data["reply"] = {
            "id": original.id,
            "author": "" if deleted else original.author.full_name,
            "text": "Message deleted" if deleted else text,
            "deleted": deleted,
        }
    if message.kind == "text":
        data["text"] = message.text_shown
        if moderator and message.was_filtered:
            data["original"] = message.text_original
    elif message.kind == "sticker":
        data["sticker"] = f"/static/stickers/{message.sticker}.svg"
        data["label"] = STICKERS.get(message.sticker, "Sticker")
    elif message.kind == "image" and message.image:
        data["image"] = message_url(message.image)
    return data


def preview(message: ChatMessage | None, viewer: User) -> str:
    """Строка под названием комнаты в списке."""
    if message is None:
        return "No messages yet"
    if message.deleted_at is not None:
        body = "Message deleted"
    elif message.kind == "sticker":
        body = "Sticker"
    elif message.kind == "image":
        body = "Photo"
    else:
        body = message.text_shown or ""
    return ("You: " if message.author_id == viewer.id else "") + body


def last_messages(db: DbSession, room_ids: list[int]) -> dict[int, ChatMessage]:
    if not room_ids:
        return {}
    last_ids = select(func.max(ChatMessage.id)).where(ChatMessage.room_id.in_(room_ids)).group_by(ChatMessage.room_id)
    return {m.room_id: m for m in db.scalars(select(ChatMessage).where(ChatMessage.id.in_(last_ids)))}


# ---------- непрочитанные ----------


def mark_read(db: DbSession, user_id: int, room_id: int, message_id: int) -> None:
    """Отметка только растёт: старое «прочитано» не откатывает новое."""
    mark = db.get(ChatReadMark, (room_id, user_id))
    if mark is None:
        db.add(ChatReadMark(room_id=room_id, user_id=user_id, last_read_message_id=message_id))
    elif message_id > mark.last_read_message_id:
        mark.last_read_message_id = message_id
    else:
        return
    try:
        db.commit()
    except IntegrityError:  # отметку создал параллельный запрос
        db.rollback()
        mark_read(db, user_id, room_id, message_id)


def unread_counts(db: DbSession, user: User, room_ids: list[int]) -> dict[int, int]:
    """Непрочитанные чужие неудалённые сообщения по комнатам."""
    if not room_ids:
        return {}
    mark = ChatReadMark
    stmt = (
        select(ChatMessage.room_id, func.count())
        .outerjoin(mark, and_(mark.room_id == ChatMessage.room_id, mark.user_id == user.id))
        .where(
            ChatMessage.room_id.in_(room_ids),
            ChatMessage.author_id != user.id,
            ChatMessage.deleted_at.is_(None),
            ChatMessage.id > func.coalesce(mark.last_read_message_id, 0),
        )
        .group_by(ChatMessage.room_id)
    )
    return dict(db.execute(stmt).all())


def unread_total(db: DbSession, user: User) -> int:
    return sum(unread_counts(db, user, [r.id for r in rooms_for(db, user)]).values())


# ---------- закреплённые комнаты ----------


def pinned_room_ids(db: DbSession, user_id: int, room_ids: list[int]) -> set[int]:
    if not room_ids:
        return set()
    return set(db.scalars(
        select(ChatPin.room_id).where(ChatPin.user_id == user_id, ChatPin.room_id.in_(room_ids))
    ))


def toggle_pin(db: DbSession, user_id: int, room_id: int) -> bool:
    """Закрепляет или открепляет комнату для пользователя. Возвращает новое состояние."""
    existing = db.get(ChatPin, (room_id, user_id))
    if existing is not None:
        db.delete(existing)
        db.commit()
        return False
    db.add(ChatPin(room_id=room_id, user_id=user_id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return True
