import re

from fastapi.testclient import TestClient

from app import chat
from app.auth import login_guard
from app.main import app
from app.models import Group, StampTransaction, StampType, User
from tests.factories import login_as, make_group, make_user, seed_filter


def setup_teacher(client, db, login="teach1"):
    t = make_user(db, role="teacher", login=login)
    g = make_group(db, t)
    login_as(client, login)
    return t, g


def new_student(client, g, **over):
    data = {"first_name": "Петя", "last_name": "Котов", "login": "petya.kotov", **over}
    return client.post(f"/teacher/groups/{g.id}/students", data=data)


def kid_client(login="kid"):
    kid = TestClient(app, headers={"Origin": "http://testserver"})
    login_as(kid, login)
    return kid


# ---------- ученики: создание ----------


def test_create_student_shows_temp_password_once(client, db):
    t, g = setup_teacher(client, db)
    r = client.post(
        f"/teacher/groups/{g.id}/students",
        data={"first_name": "Петя", "last_name": "Котов", "login": "petya.kotov"},
    )
    assert r.status_code == 200 and "It’s shown only once." in r.text
    pwd = re.search(r'data-temp-password="([^"]+)"', r.text).group(1)
    s = db.query(User).filter_by(login="petya.kotov").one()
    assert s.group_id == g.id and s.must_change_password and s.role == "student"
    client.post("/logout")
    assert login_as(client, "petya.kotov", pwd).headers["location"] == "/password/new"


def test_temp_password_page_is_not_cached(client, db):
    t, g = setup_teacher(client, db)
    assert new_student(client, g).headers["cache-control"] == "no-store"


def test_login_is_normalized_on_create(client, db):
    t, g = setup_teacher(client, db)
    new_student(client, g, login="  Petya.Kotov ")
    assert db.query(User).filter_by(login="petya.kotov").count() == 1


def test_duplicate_login_friendly(client, db):
    t, g = setup_teacher(client, db)
    data = {"first_name": "Петя", "last_name": "Котов", "login": "petya"}
    client.post(f"/teacher/groups/{g.id}/students", data=data)
    r = client.post(f"/teacher/groups/{g.id}/students", data=data)
    assert r.status_code == 200 and "That username is already taken" in r.text
    assert db.query(User).filter_by(login="petya").count() == 1


def test_duplicate_login_race_is_friendly(client, db, monkeypatch):
    """Двойное нажатие: проверка занятости прошла, а вставка упёрлась в уникальный индекс."""
    t, g = setup_teacher(client, db)
    make_user(db, login="petya")
    from app.routes import teacher

    monkeypatch.setattr(teacher, "login_taken", lambda db, login: False)
    r = new_student(client, g, login="petya")
    assert r.status_code == 200 and "That username is already taken" in r.text
    assert db.query(User).filter_by(login="petya").count() == 1


def test_create_student_validation(client, db):
    t, g = setup_teacher(client, db)
    r = new_student(client, g, login="Пе")
    assert "Use 3–32 characters in the username: English letters, numbers, periods, hyphens, or underscores" in r.text
    r = new_student(client, g, first_name="  ", login="ok.login")
    assert "Enter a first and last name" in r.text
    r = new_student(client, g, last_name="К" * 51, login="ok.login")
    assert "First and last names must each be at most 50 characters" in r.text
    assert db.query(User).filter_by(role="student").count() == 0
    # введённое не пропадает
    assert 'value="Петя"' in r.text


def test_create_student_in_foreign_group_404(client, db):
    other = make_user(db, role="teacher", login="teach2")
    g2 = make_group(db, other)
    setup_teacher(client, db)
    assert new_student(client, g2).status_code == 404
    assert client.get(f"/teacher/groups/{g2.id}/students/new").status_code == 404
    assert db.query(User).filter_by(login="petya.kotov").count() == 0


def test_login_suggest(client, db):
    t, g = setup_teacher(client, db)
    make_user(db, login="petya.kotov")
    r = client.get("/teacher/login-suggest", params={"first_name": "Петя", "last_name": "Котов"})
    assert r.text == "petya.kotov2"
    # порядок параметров в запросе не важен (так уходит второй запрос, когда меняют фамилию)
    r = client.get("/teacher/login-suggest", params={"last_name": "Котов", "first_name": "Вася"})
    assert r.text == "vasya.kotov"


def test_login_suggest_empty_when_nothing_usable(client, db):
    setup_teacher(client, db)
    r = client.get("/teacher/login-suggest", params={"first_name": "Я", "last_name": ""})  # «ya» — короче 3
    assert r.status_code == 200 and r.text == ""
    r = client.get("/teacher/login-suggest", params={"first_name": "!!", "last_name": "??"})
    assert r.text == ""


def test_login_suggest_needs_teacher(client, db):
    make_user(db, login="kid")
    login_as(client, "kid")
    assert client.get("/teacher/login-suggest").status_code == 403


# ---------- доступ ----------


def test_foreign_group_404(client, db):
    other = make_user(db, role="teacher", login="teach2")
    g2 = make_group(db, other)
    s2 = make_user(db, login="s2x", group=g2)
    setup_teacher(client, db)
    assert client.get(f"/teacher/groups/{g2.id}").status_code == 404
    assert client.post(f"/teacher/students/{s2.id}/reset-password").status_code == 404
    assert client.post(f"/teacher/groups/{g2.id}/rename", data={"name": "Моя"}).status_code == 404
    db.refresh(g2)
    assert g2.name == "Группа 1"


def test_student_cannot_open_teacher(client, db):
    make_user(db, login="kid")
    login_as(client, "kid")
    assert client.get("/teacher").status_code == 403


def test_teacher_account_is_not_a_student_target(client, db):
    t, g = setup_teacher(client, db)
    colleague = make_user(db, role="teacher", login="teach2", group=g)  # даже если вдруг привязан к группе
    assert client.get(f"/teacher/students/{colleague.id}").status_code == 404
    assert client.post(f"/teacher/students/{colleague.id}/reset-password").status_code == 404
    assert client.post(f"/teacher/students/{t.id}/deactivate").status_code == 404
    assert client.get("/teacher/students/99999").status_code == 404


def test_admin_sees_all_groups_and_students(client, db):
    teacher = make_user(db, role="teacher", login="teach2", first_name="Анна", last_name="Смирнова")
    g = make_group(db, teacher, name="Ракеты")
    s = make_user(db, login="kid", group=g)
    make_user(db, role="admin", login="boss")
    login_as(client, "boss")
    r = client.get("/teacher")
    assert "Ракеты" in r.text and "Анна Смирнова" in r.text
    assert client.get(f"/teacher/groups/{g.id}").status_code == 200
    assert client.get(f"/teacher/students/{s.id}").status_code == 200


# ---------- группы ----------


def test_groups_list_shows_only_own(client, db):
    other = make_user(db, role="teacher", login="teach2")
    make_group(db, other, name="Чужая")
    setup_teacher(client, db)
    r = client.get("/teacher")
    assert "Группа 1" in r.text and "Чужая" not in r.text


def test_create_group(client, db):
    t, g = setup_teacher(client, db)
    r = client.post("/teacher/groups", data={"name": "  Звёздочки "}, follow_redirects=False)
    assert r.status_code == 303
    new = db.query(Group).filter_by(name="Звёздочки").one()
    assert new.teacher_id == t.id
    assert r.headers["location"] == f"/teacher/groups/{new.id}"


def test_create_group_requires_name(client, db):
    setup_teacher(client, db)
    groups_html = client.get("/teacher/groups").text
    assert 'profile-password-toggle">Create group</summary>' in groups_html
    assert '<details class="profile-password" open>' not in groups_html
    assert groups_html.index("Create group</summary>") < groups_html.index('href="/tasks"')
    r = client.post("/teacher/groups", data={"name": "   "})
    assert r.status_code == 200 and "Enter a group name" in r.text and '<details class="profile-password" open>' in r.text
    assert db.query(Group).count() == 1


def test_rename_group(client, db):
    t, g = setup_teacher(client, db)
    r = client.post(f"/teacher/groups/{g.id}/rename", data={"name": " Ракеты "}, follow_redirects=False)
    assert r.status_code == 303
    db.refresh(g)
    assert g.name == "Ракеты"
    r = client.post(f"/teacher/groups/{g.id}/rename", data={"name": ""})
    assert "Enter a group name" in r.text
    db.refresh(g)
    assert g.name == "Ракеты"


def test_group_page_badges(client, db):
    t, g = setup_teacher(client, db)
    make_user(db, login="okkid", group=g, first_name="Аня")
    make_user(db, login="offkid", group=g, is_active=False, first_name="Боря")
    make_user(db, login="lockkid", group=g, first_name="Вася")
    for _ in range(5):
        login_guard.register_failure(db, "lockkid", "testclient")
    r = client.get(f"/teacher/groups/{g.id}")
    assert r.status_code == 200
    rows = {m.group(1): m.group(0) for m in re.finditer(r'<li[^>]*data-login="([^"]+)".*?</li>', r.text, re.S)}
    assert "Inactive" not in rows["okkid"] and "Locked" not in rows["okkid"]
    assert "Inactive" in rows["offkid"]
    assert "Locked" in rows["lockkid"]


# ---------- карточка ученика ----------


def test_student_page_actions(client, db):
    t, g = setup_teacher(client, db)
    s = make_user(db, login="kid", group=g)
    r = client.get(f"/teacher/students/{s.id}")
    assert r.status_code == 200
    assert f"/teacher/students/{s.id}/reset-password" in r.text and "data-confirm" in r.text
    assert "Deactivate" in r.text and "Activate" not in r.text.replace("Deactivate", "")
    client.post(f"/teacher/students/{s.id}/deactivate")
    assert "Activate" in client.get(f"/teacher/students/{s.id}").text


def test_reset_password_kicks_student(client, db):
    t, g = setup_teacher(client, db)
    s = make_user(db, login="kid", group=g)
    kid = kid_client()
    r = client.post(f"/teacher/students/{s.id}/reset-password")
    assert r.status_code == 200 and "It’s shown only once." in r.text
    assert r.headers["cache-control"] == "no-store"
    pwd = re.search(r'data-temp-password="([^"]+)"', r.text).group(1)
    db.refresh(s)
    assert s.must_change_password
    assert kid.get("/", follow_redirects=False).headers["location"] == "/login"
    assert login_as(client, "kid", pwd).headers["location"] == "/password/new"


def test_deactivate_logs_out_immediately(client, db):
    t, g = setup_teacher(client, db)
    s = make_user(db, login="kid", group=g)
    kid = kid_client()
    client.post(f"/teacher/students/{s.id}/deactivate")
    assert kid.get("/", follow_redirects=False).headers["location"] == "/login"
    assert login_as(kid, "kid").status_code == 200  # «Неверный логин или пароль»


def test_activate(client, db):
    t, g = setup_teacher(client, db)
    s = make_user(db, login="kid", group=g, is_active=False)
    client.post(f"/teacher/students/{s.id}/activate")
    db.refresh(s)
    assert s.is_active
    assert login_as(client, "kid").headers["location"] == "/"


def test_unlock(client, db):
    t, g = setup_teacher(client, db)
    s = make_user(db, login="kid", group=g)
    for _ in range(5):
        login_guard.register_failure(db, "kid", "testclient")
    client.post(f"/teacher/students/{s.id}/unlock")
    assert login_guard.blocked_until(db, "kid", "testclient") is None


def test_unlock_clears_classroom_ip_block(client, db):
    t, g = setup_teacher(client, db)
    s = make_user(db, login="kid", group=g)
    login_guard.register_failure(db, "kid", "testclient")
    for i in range(19):
        login_guard.register_failure(db, f"other{i}", "testclient")  # 20 неудач с одного IP: блок на весь класс
    assert login_guard.blocked_until(db, "mate", "testclient") is not None
    assert "Locked" in client.get(f"/teacher/students/{s.id}").text
    assert "Unlock sign-in" in client.get(f"/teacher/students/{s.id}").text
    client.post(f"/teacher/students/{s.id}/unlock")
    db.expire_all()
    assert login_guard.blocked_until(db, "mate", "testclient") is None
    assert "Unlock sign-in" not in client.get(f"/teacher/students/{s.id}").text


def test_edit_student_name(client, db):
    t, g = setup_teacher(client, db)
    s = make_user(db, login="kid", group=g)
    r = client.post(
        f"/teacher/students/{s.id}/edit", data={"first_name": " Маша ", "last_name": "Ким", "group_id": g.id}
    )
    assert r.status_code == 200
    db.refresh(s)
    assert (s.first_name, s.last_name) == ("Маша", "Ким")
    r = client.post(f"/teacher/students/{s.id}/edit", data={"first_name": "", "last_name": "Ким", "group_id": g.id})
    assert "Enter a first and last name" in r.text
    db.refresh(s)
    assert s.first_name == "Маша"


def test_move_only_to_own_group(client, db):
    t, g = setup_teacher(client, db)
    g_own2 = make_group(db, t, name="Группа 2")
    other = make_user(db, role="teacher", login="teach2")
    g_foreign = make_group(db, other)
    s = make_user(db, login="kid", group=g)
    client.post(
        f"/teacher/students/{s.id}/edit", data={"first_name": "Петя", "last_name": "К", "group_id": g_foreign.id}
    )
    db.refresh(s)
    assert s.group_id == g.id
    client.post(f"/teacher/students/{s.id}/edit", data={"first_name": "Петя", "last_name": "К", "group_id": g_own2.id})
    db.refresh(s)
    assert s.group_id == g_own2.id
    r = client.post(f"/teacher/students/{s.id}/edit", data={"first_name": "Петя", "last_name": "К", "group_id": "abc"})
    assert r.status_code == 404


def test_remove_and_restore_student_keeps_account_and_progress(client, db):
    _, group = setup_teacher(client, db)
    student = make_user(db, login="kid", group=group)
    stamp_type = StampType(name="Test stamp", color="green", icon="star")
    db.add(stamp_type)
    db.flush()
    stamp = StampTransaction(student_id=student.id, stamp_type_id=stamp_type.id, amount=3, reason="manual")
    db.add(stamp)
    db.commit()

    base = f"/teacher/groups/{group.id}/students/{student.id}"
    classroom = chat.group_room(db, group.id)
    direct = chat.direct_room(db, student.id)
    kid = kid_client()
    assert f'{base}/remove' in client.get(f"/teacher/students/{student.id}").text
    assert client.post(f"{base}/remove", follow_redirects=False).status_code == 303

    db.refresh(student)
    assert student.group_id is None and student.removed_from_group_id == group.id and student.is_active
    assert kid.get("/profile", follow_redirects=False).status_code == 200
    assert kid.get(f"/chat/{classroom.id}").status_code == 404
    assert kid.get(f"/chat/{direct.id}").status_code == 404
    page = client.get(f"/teacher/groups/{group.id}").text
    assert 'data-login="kid"' not in page and f"{base}/restore" in page
    assert client.post(f"{base}/remove").status_code == 404

    assert client.post(f"{base}/restore", follow_redirects=False).status_code == 303
    db.refresh(student)
    db.refresh(stamp)
    assert student.group_id == group.id and student.removed_from_group_id is None and student.is_active
    assert stamp.student_id == student.id and stamp.amount == 3
    assert kid.get(f"/chat/{classroom.id}").status_code == 200
    assert kid.get(f"/chat/{direct.id}").status_code == 200
    assert client.post(f"{base}/restore").status_code == 404


def test_student_membership_changes_require_group_ownership(client, db):
    teacher, group = setup_teacher(client, db)
    second_group = make_group(db, teacher, name="Second class")
    student = make_user(db, group=group)
    outsider = make_user(db, role="teacher")
    base = f"/teacher/groups/{group.id}/students/{student.id}"
    login_as(client, outsider.login)
    assert client.post(f"{base}/remove").status_code == 404
    login_as(client, teacher.login)
    assert client.post(f"{base}/remove", follow_redirects=False).status_code == 303
    assert client.post(f"/teacher/groups/{second_group.id}/students/{student.id}/restore").status_code == 404
    login_as(client, outsider.login)
    assert client.post(f"{base}/restore").status_code == 404


def test_create_student_rejects_bad_name(client, db):
    seed_filter(db)
    t, g = setup_teacher(client, db)
    r = new_student(client, g, first_name="Сука", login="ok.login")
    assert "Choose a name without flagged words" in r.text
    assert db.query(User).filter_by(role="student").count() == 0
    assert new_student(client, g, first_name="Мандарин", login="ok.login2").status_code == 200
    assert db.query(User).filter_by(login="ok.login2").count() == 1


def test_teacher_views_and_edits_student_bio_and_sees_previous_photos(client, db):
    from io import BytesIO
    from PIL import Image

    seed_filter(db)
    _, group = setup_teacher(client, db)
    student = make_user(db, login="kid", group=group)
    student.bio = "Old bio"
    db.commit()

    def _jpeg():
        b = BytesIO()
        Image.new("RGB", (600, 600), "red").save(b, "JPEG")
        return b.getvalue()

    # Teacher uploads two avatars so the first moves to Previous photos.
    assert client.post(f"/teacher/students/{student.id}/avatar", files={"photo": ("a.jpg", _jpeg(), "image/jpeg")}).status_code == 200
    assert client.post(f"/teacher/students/{student.id}/avatar", files={"photo": ("b.jpg", _jpeg(), "image/jpeg")}).status_code == 200

    page = client.get(f"/teacher/students/{student.id}").text
    assert "Old bio" in page and "Previous photos" in page and "Replaced on" in page

    bad = client.post(f"/teacher/students/{student.id}/edit", data={
        "first_name": student.first_name, "last_name": student.last_name, "group_id": str(group.id), "bio": "Сука",
    })
    assert "Choose different wording for About me" in bad.text

    ok = client.post(f"/teacher/students/{student.id}/edit", data={
        "first_name": "Updated", "last_name": "Kid", "group_id": str(group.id), "bio": "Likes chess and English",
    })
    assert "Changes saved" in ok.text and "Likes chess and English" in ok.text
    db.refresh(student)
    assert (student.first_name, student.last_name, student.bio) == ("Updated", "Kid", "Likes chess and English")


def test_teacher_can_reassign_removed_student_and_sees_pets_and_activity_on_home(client, db):
    from datetime import timedelta
    from app import pets
    from app.models import Attempt, PetConfig, PetSpecies, StampType
    from app.timeutil import moscow_today, utcnow
    from app import stamps

    teacher, g1 = setup_teacher(client, db)
    g2 = make_group(db, teacher, name="Second class")
    kid = make_user(db, login="kid", group=g1, first_name="Tom", last_name="Hardy")
    inactive = make_user(db, login="off", group=g1, is_active=False)
    cat = PetSpecies(code="cat", name="Кошечка", price=15, sort_order=1)
    star = StampType(name="Common", icon="star", color="yellow", ranking_points=1)
    db.add_all([cat, PetConfig(id=1), star])
    db.commit()

    # Removed student can still be opened and moved directly into another group.
    assert client.post(f"/teacher/groups/{g1.id}/students/{kid.id}/remove", follow_redirects=False).status_code == 303
    card = client.get(f"/teacher/students/{kid.id}")
    assert card.status_code == 200 and "Removed from group" in card.text
    assert client.post(f"/teacher/students/{kid.id}/edit", data={
        "first_name": "Tom", "last_name": "Hardy", "group_id": str(g2.id),
    }).status_code == 200
    db.refresh(kid)
    assert kid.group_id == g2.id and kid.removed_from_group_id is None

    # Teacher home shows active student counts only, teacher pet reminder, and student activity feed.
    pets.buy_pet(db, teacher, cat.id, "Whiskers", today=moscow_today() - timedelta(days=1))
    stamps.give(db, teacher, kid, star.id, 3)
    db.add(Attempt(
        student_id=kid.id, date=moscow_today(), source="pool", question_ids=[1, 2],
        correct_count=2, total_count=2, finished_at=utcnow(),
    ))
    db.commit()

    home = client.get("/teacher").text
    for href in ('href="/teacher"', 'href="/teacher/groups"', 'href="/chat"', 'href="/shop"', 'href="/profile"'):
        assert href in home
    assert "0 students" in home and "1 student" in home  # g1 has only inactive student
    assert "Your pets need care" in home and "Whiskers" in home
    assert "Recent student activity" in home and "Tom Hardy" in home and "Completed assignment" in home
    assert inactive.full_name not in home

    # Group page includes compact Add student form, inline rename pencil, and Ranking link (no Group ranking or Group shop).
    g2_page = client.get(f"/teacher/groups/{g2.id}").text
    assert "Add student" in g2_page and 'aria-label="Rename group"' in g2_page
    assert ">Ranking</a>" in g2_page and "Group ranking" not in g2_page
    assert f"/shop/groups/{g2.id}" not in g2_page
    assert f'href="/teacher/groups/{g2.id}"' in client.get(f"/ranking?group_id={g2.id}").text
    student_card = client.get(f"/teacher/students/{kid.id}").text
    assert "Edit student profile" in student_card and "student-edit-grid" in student_card
