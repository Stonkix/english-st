"""Чат: список комнат, переписка, история (JSON), картинки, реакции, удаление и WebSocket /ws/chat (§8.6).

Текст и стикеры идут через WebSocket, картинки — POST-загрузкой; после сохранения сервер рассылает событие
всем участникам комнаты, в том числе отправителю (так у него на всех устройствах одинаково).
"""

import asyncio
import json
import logging
import re
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState

from app import chat, notifications, stamps
from app.auth.deps import require_user
from app.auth.sessions import COOKIE_NAME, get_session_user
from app.chat_hub import Connection, hub
from app.db import SessionLocal, get_db
from app.images import CHAT_UPLOAD_BYTES, InvalidImage, read_limited, save_chat_image
from app.models import ChatMessage, ChatRoom, User
from app.origin import same_site
from app.params import MAX_ID, Id
from app.social import friends, groups_for_chat
from app.templating import avatar_url, templates

router = APIRouter()

BAD_IMAGE = "This file is not a valid image"
REPLY_UNAVAILABLE = "The original message is no longer available."
_JSON_PATH = re.compile(r"/chat/(\d+/(messages|reactions|image)|messages/\d+/(delete|reaction))")
# Один процесс обслуживает чат. Запись реакции, её рассылка и удаление сообщения идут по порядку.
_message_change_lock = Lock()


class ReactionChange(BaseModel):
    kind: chat.ReactionKind | None


def is_json_path(path: str) -> bool:
    """Адреса, которые зовёт chat.js: ошибки там — JSON, а не страница (см. main.py)."""
    return _JSON_PATH.fullmatch(path) is not None


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _room_or_404(db: DbSession, user: User, room_id: int) -> ChatRoom:
    room = db.get(ChatRoom, room_id)
    if room is None or not chat.can_access(db, user, room):
        raise HTTPException(404)
    return room


def _message_and_room(db: DbSession, user: User, message_id: int) -> tuple[ChatMessage, ChatRoom]:
    message = db.get(ChatMessage, message_id)
    if message is None:
        raise HTTPException(404)
    return message, _room_or_404(db, user, message.room_id)


def _reply_target(db: DbSession, room_id: int, reply_to: int | None) -> int | None:
    if reply_to is not None:
        original = db.get(ChatMessage, reply_to)
        if original is None or original.room_id != room_id or original.deleted_at is not None:
            raise chat.ChatError(REPLY_UNAVAILABLE)
    return reply_to


def _serialize_history(db: DbSession, rows: list[ChatMessage], user: User, moderator: bool) -> list[dict]:
    if not rows:
        return []
    users = chat.reaction_users(db, rows[0].room_id, rows[0].id, rows[-1].id)
    items = []
    for message in rows:
        item = chat.serialize(message, moderator)
        if not item["deleted"]:
            item["reaction"] = chat.reaction_state(users.get(message.id, {}), user.id)
        items.append(item)
    return items


def _broadcast(db: DbSession, room: ChatRoom, make) -> None:
    """make(moderator) -> событие; каждый участник получает свой вариант."""
    variants = {flag: make(flag) for flag in (False, True)}
    hub.send({uid: variants[mod] for uid, mod in chat.participants(db, room).items()})


def _broadcast_message(db: DbSession, room: ChatRoom, message: ChatMessage, client_id: str | None = None) -> None:
    """Событие всем участникам; notify — показать ли всплывающее окно. Тем, кто не на сайте, — Web Push."""
    recipients = notifications.message_recipients(db, room, message)
    info = notifications.room_info(db, room)
    variants = {}
    for moderator in (False, True):
        event = {"type": "message", "message": chat.serialize(message, moderator), "room": info}
        if client_id:
            event["client_id"] = client_id
        variants[moderator] = event
    hub.send({
        uid: {**variants[moderator], "notify": uid in recipients}
        for uid, moderator in chat.participants(db, room).items()
    })
    try:
        notifications.notify_message(db, room, message, recipients, info["title"])
    except Exception:  # noqa: BLE001 — сообщение уже сохранено, сбой push не должен его отменять
        logging.exception("Чат: не удалось отправить push-уведомление")


# ---------- счётчик в меню ----------


def unread_for_nav(user) -> int:
    """Число непрочитанных на вкладке Chats."""
    if user is None or getattr(user, "id", None) is None:
        return 0
    try:
        with SessionLocal() as db:
            fresh = db.get(User, user.id)
            return chat.unread_total(db, fresh) if fresh is not None else 0
    except Exception:
        logging.exception("Чат: не удалось посчитать непрочитанные")
        return 0


templates.env.globals["chat_unread"] = unread_for_nav


# ---------- страницы ----------


def _room_items(db: DbSession, user: User) -> list[dict]:
    rooms = chat.rooms_for(db, user)
    last = chat.last_messages(db, [room.id for room in rooms])
    unread = chat.unread_counts(db, user, list(last))
    pinned = chat.pinned_room_ids(db, user.id, list(last))
    items = []
    for room in rooms:
        message = last.get(room.id)
        if message is None:
            continue
        items.append({
            "room": room,
            "title": chat.room_title(db, room, user),
            "person": chat.room_avatar_user(db, room, user),
            "preview": chat.preview(message, user),
            "time": chat.serialize(message, False)["time"],
            "unread": unread.get(room.id, 0),
            "last_id": message.id,
            "pinned": room.id in pinned,
        })
    items.sort(key=lambda item: (not item["pinned"], -item["last_id"]))
    return items


@router.get("/friends")
@router.get("/chat/new")
def friends_page(request: Request, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    groups = groups_for_chat(db, user)
    new_chat = request.url.path == "/chat/new"
    contacts = friends(db, user, groups)
    if new_chat and user.role == "student":
        contacts = [contact for contact in contacts if contact.role != "student"]
    return templates.TemplateResponse(request, "chat/friends.html", {
        "user": user, "contacts": contacts, "groups": groups, "new_chat": new_chat,
    })


@router.post("/chat/new/{kind}/{target_id}")
def open_chat(kind: str, target_id: Id, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    groups = groups_for_chat(db, user)
    if kind == "group" and any(group.id == target_id for group in groups):
        room = chat.group_room(db, target_id)
    elif kind == "person":
        contact = next((person for person in friends(db, user, groups) if person.id == target_id), None)
        if contact is None or user.role == contact.role == "student":
            raise HTTPException(404)
        room = chat.direct_room(db, user.id if user.role == "student" else contact.id)
    else:
        raise HTTPException(404)
    return RedirectResponse(f"/chat/{room.id}", status_code=303)


@router.get("/chat")
def rooms_page(request: Request, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    return templates.TemplateResponse(request, "chat/rooms.html", {"user": user, "items": _room_items(db, user)})


@router.get("/chat/sidebar")
def sidebar(request: Request, current: Annotated[int, Query(ge=1, le=MAX_ID)],
            user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    room = _room_or_404(db, user, current)
    return templates.TemplateResponse(request, "partials/chat_rooms.html", {
        "user": user, "room": room, "items": _room_items(db, user),
    }, headers={"Cache-Control": "private, no-store"})


@router.post("/chat/{room_id}/pin")
def toggle_pin(
    room_id: Id,
    request: Request,
    current: Annotated[int | None, Form(ge=1, le=MAX_ID)] = None,
    user: User = Depends(require_user),
    db: DbSession = Depends(get_db),
):
    room = _room_or_404(db, user, room_id)
    chat.toggle_pin(db, user.id, room.id)
    active = None
    if current is not None:
        candidate = db.get(ChatRoom, current)
        if candidate is not None and chat.can_access(db, user, candidate):
            active = candidate
    if request.headers.get("hx-request") == "true":
        return templates.TemplateResponse(request, "partials/chat_rooms.html", {
            "user": user, "room": active, "items": _room_items(db, user),
        }, headers={"Cache-Control": "private, no-store"})
    return RedirectResponse(f"/chat/{active.id}" if active else "/chat", status_code=303)


@router.get("/chat/{room_id}")
def room_page(room_id: Id, request: Request, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    room = _room_or_404(db, user, room_id)
    moderator = chat.can_moderate(db, user, room)
    messages = chat.history(db, room)
    if messages:
        chat.mark_read(db, user.id, room.id, messages[-1].id)
    person = chat.room_avatar_user(db, room, user)
    data = {
        "room_id": room.id,
        "kind": room.kind,
        "me": user.id,
        "moderator": moderator,
        "messages": _serialize_history(db, messages, user, moderator),
        "has_more": len(messages) == chat.PAGE_SIZE,
        "text_max": chat.TEXT_MAX,
        "swear_reason": stamps.PENALTY_REASON_SWEARING,
        "reactions": [{"id": kind, "emoji": emoji, "label": label} for kind, (emoji, label) in chat.REACTIONS.items()],
        "stickers": [{"id": key, "label": label, "url": f"/static/stickers/{key}.svg"} for key, label in chat.STICKERS.items()],
    }
    context = {
        "user": user,
        "room": room,
        "title": chat.room_title(db, room, user),
        "person": person,
        "person_avatar": avatar_url(person),
        "items": _room_items(db, user),
        "data": data,
    }
    headers = {"Cache-Control": "private, no-store"} if moderator else None
    return templates.TemplateResponse(request, "chat/room.html", context, headers=headers)


@router.get("/chat/{room_id}/messages")
def messages(
    room_id: Id,
    response: Response,
    before: int | None = Query(None, ge=1, le=MAX_ID),
    after: int | None = Query(None, ge=0, le=MAX_ID),
    user: User = Depends(require_user),
    db: DbSession = Depends(get_db),
):
    room = _room_or_404(db, user, room_id)
    moderator = chat.can_moderate(db, user, room)
    if moderator:
        response.headers["Cache-Control"] = "private, no-store"
    rows = chat.history(db, room, before=before, after=after)
    return {"messages": _serialize_history(db, rows, user, moderator), "has_more": len(rows) == chat.PAGE_SIZE}


@router.get("/chat/{room_id}/reactions")
def reactions(
    room_id: Id,
    response: Response,
    first: Annotated[int, Query(ge=1, le=MAX_ID)],
    last: Annotated[int, Query(ge=1, le=MAX_ID)],
    user: User = Depends(require_user),
    db: DbSession = Depends(get_db),
):
    _room_or_404(db, user, room_id)
    response.headers["Cache-Control"] = "private, no-store"
    return {
        message_id: chat.reaction_state(users, user.id)
        for message_id, users in chat.reaction_users(db, room_id, first, last).items()
    }


@router.put("/chat/messages/{message_id}/reaction")
def react(message_id: Id, change: ReactionChange, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    with _message_change_lock:
        message, room = _message_and_room(db, user, message_id)
        if message.deleted_at is not None:
            return _error(404, "Message deleted")
        changed = chat.set_reaction(db, message_id, user.id, change.kind)
        users = chat.reaction_users(db, room.id, message_id, message_id).get(message_id, {})
        if changed:
            hub.send({
                uid: {"type": "reaction", "room_id": room.id, "id": message_id, "state": chat.reaction_state(users, uid)}
                for uid in chat.participants(db, room)
            })
        return chat.reaction_state(users, user.id)


@router.post("/chat/{room_id}/image")
def upload_image(
    room_id: Id,
    image: UploadFile = File(...),
    reply_to: Annotated[int | None, Form(ge=1, le=MAX_ID)] = None,
    user: User = Depends(require_user),
    db: DbSession = Depends(get_db),
):
    room = _room_or_404(db, user, room_id)
    try:
        reply_to_id = _reply_target(db, room.id, reply_to)
    except chat.ChatError as exc:
        return _error(400, str(exc))
    try:
        chat.check_rate(user)  # до обработки: она дорогая
    except chat.ChatError as exc:
        return _error(429, str(exc))
    try:
        rel = save_chat_image(room.id, read_limited(image.file, CHAT_UPLOAD_BYTES))
    except InvalidImage:
        return _error(400, BAD_IMAGE)
    message = chat.post_image(db, user, room, rel, reply_to_id=reply_to_id)
    _broadcast_message(db, room, message)
    return {"message": chat.serialize(message, chat.can_moderate(db, user, room))}


@router.post("/chat/messages/{message_id}/delete")
def delete(message_id: Id, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    with _message_change_lock:
        message, room = _message_and_room(db, user, message_id)
        if not chat.delete_message(db, user, message, chat.can_moderate(db, user, room)):
            return _error(403, "You can’t delete this message")
        _broadcast(db, room, lambda _: {"type": "deleted", "room_id": room.id, "id": message.id})
    return {"ok": True}


# ---------- WebSocket ----------


def _session_user(db: DbSession, token: str | None) -> User | None:
    """Пользователь подключения; проверяется на каждом сообщении — сессию могли завершить (сброс пароля)."""
    user = get_session_user(db, token)
    return None if user is None or user.must_change_password else user


def _ws_user_id(token: str | None) -> int | None:
    with SessionLocal() as db:
        user = _session_user(db, token)
        return user.id if user is not None else None


class _Closed(Exception):
    """Сессия больше не действует — подключение закрываем."""


def _ws_send(
    conn: Connection, token: str | None, room_id: int, text: str | None, sticker: str | None, client_id: str | None,
    reply_to: int | None,
) -> None:
    with _message_change_lock, SessionLocal() as db:
        user = _session_user(db, token)
        if user is None:
            raise _Closed
        room = db.get(ChatRoom, room_id)
        if room is None or not chat.can_access(db, user, room):
            raise chat.ChatError(chat.NO_ACCESS)
        if client_id:
            existing = db.scalar(select(ChatMessage.id).where(
                ChatMessage.room_id == room.id, ChatMessage.author_id == user.id, ChatMessage.client_id == client_id,
            ))
            if existing is not None:
                hub.send_one(conn, {"type": "ack", "room_id": room.id, "client_id": client_id})
                return
        reply_to_id = _reply_target(db, room.id, reply_to)
        if sticker is not None:
            message = chat.post_sticker(db, user, room, sticker, client_id=client_id, reply_to_id=reply_to_id)
        else:
            message = chat.post_text(db, user, room, text or "", client_id=client_id, reply_to_id=reply_to_id)
        _broadcast_message(db, room, message, client_id)


def _ws_read(token: str | None, room_id: int, message_id: int) -> None:
    with SessionLocal() as db:
        user = _session_user(db, token)
        if user is None:
            raise _Closed
        room = db.get(ChatRoom, room_id)
        if room is None or not chat.can_access(db, user, room):
            return
        last = db.scalar(select(func.max(ChatMessage.id)).where(ChatMessage.room_id == room.id)) or 0
        chat.mark_read(db, user.id, room.id, min(message_id, last))


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_ID else None


async def _handle(conn: Connection, token: str | None, raw: str) -> None:
    try:
        data = json.loads(raw)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    kind, room_id = data.get("type"), _int(data.get("room_id"))
    client_id = data.get("client_id") if isinstance(data.get("client_id"), str) else None
    client_id = client_id[:40] if client_id else None
    if kind == "send" and room_id:
        text, sticker = data.get("text"), data.get("sticker")
        raw_reply = data.get("reply_to")
        reply_to = _int(raw_reply)
        if not isinstance(text, str | None) or not isinstance(sticker, str | None) or len(text or "") > 10 * chat.TEXT_MAX:
            text, sticker = "", None
        try:
            if raw_reply is not None and reply_to is None:
                raise chat.ChatError(REPLY_UNAVAILABLE)
            await run_in_threadpool(_ws_send, conn, token, room_id, text, sticker, client_id, reply_to)
        except chat.ChatError as exc:
            hub.send_one(conn, {"type": "error", "client_id": client_id, "error": str(exc)})
    elif kind == "read" and room_id and _int(data.get("message_id")):
        await run_in_threadpool(_ws_read, token, room_id, data["message_id"])
    elif kind == "ping":
        hub.send_one(conn, {"type": "pong"})
    elif kind == "presence" and isinstance(data.get("visible"), bool):
        conn.visible = data["visible"]


@router.websocket("/ws/chat")
async def websocket_chat(websocket: WebSocket):
    # cookie SameSite=Lax не защищает WebSocket: чужой сайт может открыть его с нашей cookie — сверяем Origin
    if not same_site(websocket.headers.get("origin")):
        await websocket.close(code=1008)
        return
    token = websocket.cookies.get(COOKIE_NAME)
    user_id = await run_in_threadpool(_ws_user_id, token)
    if user_id is None:
        await websocket.close(code=1008)
        return
    conn = Connection(websocket, user_id)
    hub.add(conn)
    writer = None
    try:
        await websocket.accept()
        writer = asyncio.create_task(conn.writer())
        while True:
            await _handle(conn, token, await websocket.receive_text())
    except (WebSocketDisconnect, _Closed, RuntimeError):  # RuntimeError: писатель уже закрыл соединение
        pass
    finally:
        hub.remove(conn)
        if writer is not None:
            writer.cancel()
    if websocket.application_state == WebSocketState.CONNECTED and websocket.client_state == WebSocketState.CONNECTED:
        try:
            await websocket.close(code=1008)  # сессия больше не действует
        except (RuntimeError, WebSocketDisconnect):  # клиент ушёл в тот же момент
            pass
