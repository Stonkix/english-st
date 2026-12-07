from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import chat, notifications, push
from app.cli import main as cli_main
from app.config import settings
from app.main import app
from app.models import Pet, PetCare, PetReminder, PetSpecies, PushSubscription
from tests.factories import login_as, make_group, make_user

SAMPLE_ENDPOINT = "https://fcm.googleapis.com/fcm/send/example-token-123456"
SAMPLE_KEYS = {
    "p256dh": "BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U",
    "auth": "tBHItJI5svbpez7KI4CCXg",
}


@pytest.fixture
def vapid_enabled(monkeypatch):
    public, private = push.generate_keys()
    monkeypatch.setattr(settings, "vapid_public_key", public)
    monkeypatch.setattr(settings, "vapid_private_key", private)
    push._vapid.cache_clear()
    yield public, private
    push._vapid.cache_clear()


@pytest.fixture
def captured_pushes(monkeypatch):
    sent = []

    def fake_submit(target, body, ttl, urgency, topic):
        sent.append({"target": target, "body": body, "ttl": ttl, "urgency": urgency, "topic": topic})

    monkeypatch.setattr(push, "_submit", fake_submit)
    return sent


def _make_species(db, code="cat", name="Cat", price=5) -> PetSpecies:
    sp = db.scalar(select(PetSpecies).where(PetSpecies.code == code))
    if sp is None:
        sp = PetSpecies(code=code, name=name, price=price, sort_order=1, is_active=True)
        db.add(sp)
        db.commit()
        db.refresh(sp)
    return sp


def _make_pet(db, student, name="Mursik", bought_on=date(2026, 12, 1), code="cat") -> Pet:
    sp = _make_species(db, code=code)
    pet = Pet(student_id=student.id, species_id=sp.id, name=name, bought_on=bought_on)
    db.add(pet)
    db.commit()
    db.refresh(pet)
    return pet


# ---------- подписки и настройки ----------


def test_subscribe_disabled_without_vapid(client, db):
    make_user(db, login="kid1")
    login_as(client, "kid1")
    r = client.post("/notifications/subscribe", json={"endpoint": SAMPLE_ENDPOINT, "keys": SAMPLE_KEYS})
    assert r.status_code == 503
    assert "error" in r.json()
    assert "data-chat-push-banner" not in client.get("/chat").text


def test_subscribe_rejects_untrusted_endpoint(client, db, vapid_enabled):
    make_user(db, login="kid2")
    login_as(client, "kid2")
    for bad in (
        "http://fcm.googleapis.com/fcm/send/123",
        "https://evil.example.com/push/123",
        "https://fcm.googleapis.com:8443/fcm/send/123",
    ):
        r = client.post("/notifications/subscribe", json={"endpoint": bad, "keys": SAMPLE_KEYS})
        assert r.status_code == 400


def test_subscribe_test_and_logout_cascade(client, db, vapid_enabled, captured_pushes):
    user = make_user(db, login="kid3")
    login_as(client, "kid3")

    r = client.post("/notifications/subscribe", json={"endpoint": SAMPLE_ENDPOINT, "keys": SAMPLE_KEYS})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert db.scalar(select(PushSubscription).where(PushSubscription.user_id == user.id)) is not None

    r = client.post("/notifications/test")
    assert r.status_code == 200 and r.json() == {"sent": 1}
    assert len(captured_pushes) == 1
    assert captured_pushes[0]["target"].endpoint == SAMPLE_ENDPOINT
    assert '"Notifications work on this device."' in captured_pushes[0]["body"]

    # Выход завершает сессию и каскадно удаляет подписку
    r = client.post("/logout", follow_redirects=False)
    assert r.status_code == 303
    assert db.scalar(select(PushSubscription).where(PushSubscription.user_id == user.id)) is None


def test_unsubscribe_removes_subscription(client, db, vapid_enabled):
    user = make_user(db, login="kid4")
    login_as(client, "kid4")
    client.post("/notifications/subscribe", json={"endpoint": SAMPLE_ENDPOINT, "keys": SAMPLE_KEYS})
    r = client.post("/notifications/unsubscribe", json={"endpoint": SAMPLE_ENDPOINT})
    assert r.status_code == 200
    assert db.scalar(select(PushSubscription).where(PushSubscription.user_id == user.id)) is None


def test_deliver_forgets_gone_subscription(client, db, vapid_enabled, monkeypatch):
    user = make_user(db, login="kid5")
    login_as(client, "kid5")
    client.post("/notifications/subscribe", json={"endpoint": SAMPLE_ENDPOINT, "keys": SAMPLE_KEYS})
    sub = db.scalar(select(PushSubscription).where(PushSubscription.user_id == user.id))
    sub_id = sub.id
    target = push.Target(sub_id, sub.endpoint, sub.p256dh, sub.auth)

    class GoneError(Exception):
        response = SimpleNamespace(status_code=410)

    monkeypatch.setattr(push, "_send", lambda *a, **kw: (_ for _ in ()).throw(GoneError("gone")))
    push._deliver(target, "{}", 60, "normal", None)
    db.expire_all()
    assert db.get(PushSubscription, sub_id) is None


def test_profile_notification_preferences(client, db, vapid_enabled):
    public, _ = vapid_enabled
    user = make_user(db, login="kid6")
    login_as(client, "kid6")

    r = client.get("/profile")
    assert r.status_code == 200
    assert f'data-vapid-key="{public}"' in r.text
    assert 'name="messages"' in r.text and 'name="pet_care"' in r.text

    # Во вкладке чатов рендерится скрытая плашка включения уведомлений над списком комнат
    chats = client.get("/chat")
    assert chats.status_code == 200
    assert "data-chat-push-banner" in chats.text
    assert f'data-vapid-key="{public}"' in chats.text
    assert chats.text.index("data-chat-push-banner") < chats.text.index("No chats yet")

    r = client.post("/profile/notifications", data={"messages": "1"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/profile?notifications=saved#notifications"
    db.refresh(user)
    assert user.notify_messages is True and user.notify_pets is False

    r = client.post("/profile/notifications", data={}, follow_redirects=False)
    assert r.status_code == 303
    db.refresh(user)
    assert user.notify_messages is False and user.notify_pets is False


# ---------- уведомления о сообщениях ----------


def test_message_recipients_respect_preferences_and_skip_admins(db):
    teacher = make_user(db, role="teacher", login="t_rec")
    admin = make_user(db, role="admin", login="a_rec")
    group = make_group(db, teacher, name="Stars")
    s1 = make_user(db, login="s_rec1", group=group)
    s2 = make_user(db, login="s_rec2", group=group)
    s3 = make_user(db, login="s_rec3", group=group)
    s3.notify_messages = False
    db.commit()

    room = chat.group_room(db, group.id)
    msg = chat.post_text(db, s1, room, "Hello everyone")
    recipients = notifications.message_recipients(db, room, msg)
    assert recipients == {teacher.id, s2.id}
    assert admin.id not in recipients
    assert s1.id not in recipients
    assert s3.id not in recipients


def test_chat_ws_presence_controls_push_and_inapp_notify(client, db, vapid_enabled, captured_pushes):
    teacher = make_user(db, role="teacher", login="t_ws")
    group = make_group(db, teacher, name="Sun")
    student = make_user(db, login="s_ws", group=group, first_name="Petya", last_name="Kotov")
    room = chat.direct_room(db, student.id)

    with TestClient(app, headers={"Origin": "http://testserver"}) as teacher_client:
        login_as(teacher_client, "t_ws")
        teacher_client.post("/notifications/subscribe", json={"endpoint": SAMPLE_ENDPOINT, "keys": SAMPLE_KEYS})

        # Ученик шлёт сообщение, пока учитель не на сайте → уходит Web Push
        login_as(client, "s_ws")
        with client.websocket_connect("/ws/chat") as ws_s:
            ws_s.send_json({"type": "send", "room_id": room.id, "text": "Hi teacher!"})
            ev = ws_s.receive_json()
            assert ev["type"] == "message" and ev["notify"] is False
        assert len(captured_pushes) == 1
        assert '"Petya Kotov"' in captured_pushes[0]["body"]
        assert '"Hi teacher!"' in captured_pushes[0]["body"]

        # Теперь учитель открыл сайт и виден (presence visible=True) → получает событие по WS с notify=True, push НЕ уходит
        captured_pushes.clear()
        chat.limiter.reset()
        with teacher_client.websocket_connect("/ws/chat") as ws_t, client.websocket_connect("/ws/chat") as ws_s:
            ws_t.send_json({"type": "presence", "visible": True})
            ws_t.send_json({"type": "ping"})
            assert ws_t.receive_json()["type"] == "pong"

            ws_s.send_json({"type": "send", "room_id": room.id, "text": "Are you here?"})
            assert ws_s.receive_json()["type"] == "message"
            teacher_ev = ws_t.receive_json()
            assert teacher_ev["type"] == "message"
            assert teacher_ev["notify"] is True
            assert teacher_ev["message"]["text"] == "Are you here?"
        assert captured_pushes == []


# ---------- напоминания о питомцах ----------


def test_pet_reminders_schedule_states_and_dedup(client, db, vapid_enabled, captured_pushes):
    student = make_user(db, login="pet_kid")
    pet = _make_pet(db, student, name="Barsik", bought_on=date(2026, 12, 1))
    login_as(client, "pet_kid")
    client.post("/notifications/subscribe", json={"endpoint": SAMPLE_ENDPOINT, "keys": SAMPLE_KEYS})

    # 11:30 МСК (08:30 UTC) — ещё рано
    assert notifications.send_pet_reminders(db, now=datetime(2026, 12, 2, 8, 30)) == 0
    assert captured_pushes == []

    # 12:00 МСК (09:00 UTC) — голоден и не убран
    assert notifications.send_pet_reminders(db, now=datetime(2026, 12, 2, 9, 0)) == 1
    assert len(captured_pushes) == 1
    assert "Barsik is hungry and needs cleaning up." in captured_pushes[0]["body"]
    assert '"urgent": false' in captured_pushes[0]["body"]

    # Повторно в тот же слот — не дублируем
    assert notifications.send_pet_reminders(db, now=datetime(2026, 12, 2, 10, 0)) == 0
    assert len(captured_pushes) == 1

    # Покормили дважды, но не убрали → в 19:00 МСК (16:00 UTC) напоминание про уборку
    db.add(PetCare(pet_id=pet.id, day=date(2026, 12, 2), feedings=2, cleaned=False))
    db.commit()
    assert notifications.send_pet_reminders(db, now=datetime(2026, 12, 2, 16, 0)) == 1
    assert len(captured_pushes) == 2
    assert "Barsik needs cleaning up." in captured_pushes[1]["body"]

    # Убрали → на следующий день, если всё сделано, напоминания нет
    db.add(PetCare(pet_id=pet.id, day=date(2026, 12, 3), feedings=2, cleaned=True))
    db.commit()
    assert notifications.send_pet_reminders(db, now=datetime(2026, 12, 3, 9, 0)) == 0


def test_pet_reminder_urgent_on_last_day_and_skips_bought_today(client, db, vapid_enabled, captured_pushes):
    student = make_user(db, login="pet_urgent")
    # По умолчанию runaway_days=3; куплено 1 декабря → 2 и 3 без ухода (neglected=2), 4 декабря — последний день (days_left=1)
    _make_pet(db, student, name="Luna", bought_on=date(2026, 12, 1))
    login_as(client, "pet_urgent")
    client.post("/notifications/subscribe", json={"endpoint": SAMPLE_ENDPOINT, "keys": SAMPLE_KEYS})

    # В день покупки уход не обязателен — напоминаний нет
    assert notifications.send_pet_reminders(db, now=datetime(2026, 12, 1, 16, 0)) == 0

    # 4 декабря в 12:00 МСК — последний день перед побегом!
    assert notifications.send_pet_reminders(db, now=datetime(2026, 12, 4, 9, 0)) == 1
    assert len(captured_pushes) == 1
    assert "Luna may run away!" in captured_pushes[0]["body"]
    assert '"urgent": true' in captured_pushes[0]["body"]


def test_pet_reminder_respects_user_toggle(db):
    student = make_user(db, login="pet_off")
    student.notify_pets = False
    db.commit()
    _make_pet(db, student, name="Murka", bought_on=date(2026, 12, 1))
    assert notifications.send_pet_reminders(db, now=datetime(2026, 12, 2, 9, 0)) == 0
    assert db.scalar(select(PetReminder)) is None


def test_pet_reminder_sent_via_ws_when_visible(client, db, vapid_enabled, captured_pushes):
    student = make_user(db, login="pet_ws")
    _make_pet(db, student, name="Toby", bought_on=date(2026, 12, 1))
    login_as(client, "pet_ws")
    client.post("/notifications/subscribe", json={"endpoint": SAMPLE_ENDPOINT, "keys": SAMPLE_KEYS})

    with client.websocket_connect("/ws/chat", headers={"Origin": "http://testserver"}) as ws:
        ws.send_json({"type": "presence", "visible": True})
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"

        assert notifications.send_pet_reminders(db, now=datetime(2026, 12, 2, 9, 0)) == 1
        ev = ws.receive_json()
        assert ev["type"] == "pet_reminder"
        assert "Toby" in ev["body"]
        assert ev["url"] == "/pets"
    assert captured_pushes == []


# ---------- CLI и service worker ----------


def test_cli_vapid_keys_and_sw_push_handlers(client, capsys):
    assert cli_main(["vapid-keys"]) == 0
    out = capsys.readouterr().out
    assert "VAPID_PUBLIC_KEY=" in out and "VAPID_PRIVATE_KEY=" in out

    sw = client.get("/sw.js").text
    assert 'addEventListener("push"' in sw
    assert 'addEventListener("notificationclick"' in sw
