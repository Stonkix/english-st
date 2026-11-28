from io import BytesIO

import pytest
from PIL import Image

from app.config import settings
from app.images import MAX_UPLOAD_BYTES, InvalidImage, read_limited
from tests.factories import login_as, make_user

BAD_IMAGE = "We couldn’t open the image. Try a different photo."


def jpeg(w=3000, h=2000, **save_kwargs):
    b = BytesIO()
    Image.new("RGB", (w, h), "red").save(b, "JPEG", **save_kwargs)
    return b.getvalue()


def upload(client, data, name="a.jpg", mime="image/jpeg"):
    return client.post("/profile/avatar", files={"photo": (name, data, mime)})


def test_profile_requires_login(client):
    r = client.get("/profile", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_profile_shows_name_with_inline_edit(client, db):
    make_user(db, login="kid", first_name="Маша", last_name="Лисицына")
    login_as(client, "kid")
    r = client.get("/profile")
    assert r.status_code == 200
    assert "Маша Лисицына" in r.text and "kid" in r.text
    assert 'aria-label="Edit name"' in r.text and "data-edit-form" in r.text
    assert ">МЛ<" in r.text.replace(" ", "").replace("\n", "")  # без фото — кружок с инициалами
    assert 'class="avatar avatar-lg profile-avatar-picker"' in r.text and "data-avatar-upload" in r.text
    assert "Add photo" in r.text and "Edit name" in r.text  # только aria-label/title у карандашика, не кнопка в Settings
    assert ">Edit name<" not in r.text
    assert "Sign out" in r.text


def test_avatar_upload_square_webp(client, db):
    u = make_user(db, login="kid")
    login_as(client, "kid")
    r = upload(client, jpeg())
    assert r.status_code in (200, 303)
    db.refresh(u)
    img = Image.open(settings.media_dir / u.avatar)
    assert img.format == "WEBP" and img.size == (512, 512) and not img.getexif()
    assert u.avatar.startswith(f"avatars/{u.id}/")
    page = client.get("/profile").text
    assert f'src="/media/{u.avatar}"' in page and "Change photo" in page and "Remove photo" in page


def test_avatar_strips_exif_gps(client, db):
    u = make_user(db, login="kid")
    login_as(client, "kid")
    exif = Image.Exif()
    exif[0x0112] = 6  # поворот
    exif.get_ifd(0x8825)[2] = (55.0, 45.0, 0.0)  # GPS
    exif.get_ifd(0x8825)[1] = "N"
    upload(client, jpeg(400, 300, exif=exif))
    db.refresh(u)
    raw = (settings.media_dir / u.avatar).read_bytes()
    assert b"EXIF" not in raw and b"XMP" not in raw
    assert not Image.open(BytesIO(raw)).getexif()


def test_avatar_replaced_keeps_old_file_in_history(client, db):
    u = make_user(db, login="kid")
    login_as(client, "kid")
    upload(client, jpeg(600, 600))
    db.refresh(u)
    old = settings.media_dir / u.avatar
    assert old.exists()
    upload(client, jpeg(600, 600))
    db.refresh(u)
    assert (settings.media_dir / u.avatar).exists() and old.exists()  # прежнее ушло в историю для учителя


def test_avatar_delete(client, db):
    u = make_user(db, login="kid")
    login_as(client, "kid")
    upload(client, jpeg(600, 600))
    db.refresh(u)
    path = settings.media_dir / u.avatar
    r = client.post("/profile/avatar/delete")
    assert r.status_code == 200
    db.refresh(u)
    assert u.avatar is None and path.exists()  # файл остался в истории для учителя
    assert "/media/" not in r.text


def test_avatar_not_image(client, db):
    make_user(db, login="kid")
    login_as(client, "kid")
    r = upload(client, b"not an image")
    assert r.status_code == 200 and BAD_IMAGE in r.text


def test_avatar_empty_file_and_no_file(client, db):
    make_user(db, login="kid")
    login_as(client, "kid")
    assert BAD_IMAGE in upload(client, b"").text
    r = client.post("/profile/avatar", data={"x": "1"})
    assert r.status_code == 200 and BAD_IMAGE in r.text


def test_avatar_truncated_image(client, db):
    make_user(db, login="kid")
    login_as(client, "kid")
    r = upload(client, jpeg(2000, 2000)[:500])
    assert r.status_code == 200 and BAD_IMAGE in r.text


def test_avatar_too_big(client, db):
    make_user(db, login="kid")
    login_as(client, "kid")
    r = upload(client, b"0" * (10 * 1024 * 1024 + 1))
    assert r.status_code == 200 and BAD_IMAGE in r.text


def test_avatar_decompression_bomb(client, db):
    u = make_user(db, login="kid")
    login_as(client, "kid")
    b = BytesIO()
    Image.new("1", (30000, 30000)).save(b, "PNG")  # мало байт, огромная картинка
    assert len(b.getvalue()) < MAX_UPLOAD_BYTES
    r = upload(client, b.getvalue(), "a.png", "image/png")
    assert r.status_code == 200 and BAD_IMAGE in r.text
    db.refresh(u)
    assert u.avatar is None


def test_avatar_failed_upload_keeps_old_avatar(client, db):
    u = make_user(db, login="kid")
    login_as(client, "kid")
    upload(client, jpeg(600, 600))
    db.refresh(u)
    old = u.avatar
    upload(client, b"garbage")
    db.refresh(u)
    assert u.avatar == old and (settings.media_dir / old).exists()


def test_avatar_heic(client, db):
    import pillow_heif

    pillow_heif.register_heif_opener()
    buf = BytesIO()
    try:
        Image.new("RGB", (300, 200), "blue").save(buf, "HEIF")
    except Exception as exc:  # pragma: no cover — зависит от сборки pillow_heif
        pytest.skip(f"pillow_heif не умеет сохранять HEIF в этом окружении: {exc}")
    u = make_user(db, login="kid")
    login_as(client, "kid")
    r = upload(client, buf.getvalue(), "IMG_0001.HEIC", "image/heic")
    assert r.status_code in (200, 303)
    db.refresh(u)
    assert u.avatar and Image.open(settings.media_dir / u.avatar).size == (512, 512)


def test_read_limited_stops_after_limit():
    class Endless:
        read_total = 0

        def read(self, n):
            self.read_total += n
            return b"0" * n

    stream = Endless()
    with pytest.raises(InvalidImage):
        read_limited(stream)
    assert stream.read_total == MAX_UPLOAD_BYTES + 1


def test_read_limited_small():
    assert read_limited(BytesIO(b"abc")) == b"abc"
    assert len(read_limited(BytesIO(b"0" * MAX_UPLOAD_BYTES))) == MAX_UPLOAD_BYTES


def test_avatar_url_filter(db):
    from types import SimpleNamespace

    from app.templating import templates

    f = templates.env.filters["avatar_url"]
    assert f(SimpleNamespace(avatar="avatars/1/abc.webp")) == "/media/avatars/1/abc.webp"
    assert f(SimpleNamespace(avatar=None)) is None


# ---------- смена пароля ----------

def change(client, current="Passw0rd12", new="NewPassw0rd", repeat=None):
    return client.post(
        "/profile/password",
        data={"current": current, "new": new, "repeat": new if repeat is None else repeat},
    )


def test_change_password_revokes_other_sessions(client, db):
    from fastapi.testclient import TestClient

    from app.main import app

    make_user(db, login="kid")
    other = TestClient(app, headers={"Origin": "http://testserver"})
    login_as(other, "kid")
    login_as(client, "kid")
    r = change(client)
    assert "Password changed" in r.text
    assert '<details class="profile-password">' in r.text
    assert other.get("/profile", follow_redirects=False).headers["location"] == "/login"
    assert client.get("/profile").status_code == 200


def test_change_password_new_works_old_does_not(client, db):
    make_user(db, login="kid")
    login_as(client, "kid")
    change(client)
    client.post("/logout")
    assert login_as(client, "kid", "Passw0rd12").status_code == 200  # осталась форма входа
    assert login_as(client, "kid", "NewPassw0rd").status_code == 303


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"current": "Wrong0Password"}, "Incorrect current password"),
        ({"new": "short1A", "repeat": "short1A"}, "At least 10 characters"),
        ({"new": "Привет12345"}, "English letters, numbers, and symbols only"),
        ({"repeat": "Other0Password"}, "Passwords do not match"),
        ({"new": "Passw0rd12"}, "Choose a password different from your current one"),
        ({"new": "Aa1" + "x" * 254}, "At most 256 characters"),
    ],
)
def test_change_password_errors(client, db, kwargs, message):
    u = make_user(db, login="kid")
    login_as(client, "kid")
    old_hash = u.password_hash
    r = change(client, **kwargs)
    assert r.status_code == 200 and message in r.text
    assert '<details class="profile-password" open>' in r.text
    assert "Password changed" not in r.text
    db.refresh(u)
    assert u.password_hash == old_hash


def test_change_password_too_long_current_is_wrong_not_500(client, db):
    make_user(db, login="kid")
    login_as(client, "kid")
    r = change(client, current="A1a" * 200)
    assert r.status_code == 200 and "Incorrect current password" in r.text


def test_change_password_keeps_other_users_sessions(client, db):
    from fastapi.testclient import TestClient

    from app.main import app

    make_user(db, login="kid")
    make_user(db, login="friend")
    friend = TestClient(app, headers={"Origin": "http://testserver"})
    login_as(friend, "friend")
    login_as(client, "kid")
    change(client)
    assert friend.get("/profile").status_code == 200


# ---------- память и параллельность при декодировании ----------

def test_decode_max_allowed_size_small_png_ok(client, db):
    from app.images import MAX_PIXELS

    u = make_user(db, login="kid")
    login_as(client, "kid")
    side = int(MAX_PIXELS**0.5)
    b = BytesIO()
    Image.new("1", (side, side)).save(b, "PNG")  # несколько КБ, ~50 Мп
    assert len(b.getvalue()) < 100_000
    r = upload(client, b.getvalue(), "a.png", "image/png")
    assert r.status_code in (200, 303)
    db.refresh(u)
    assert Image.open(settings.media_dir / u.avatar).size == (512, 512)


@pytest.mark.parametrize("size", [(800, 62000), (62000, 800)])
def test_decode_elongated_max_pixel_png_ok(size):
    from app.images import MAX_PIXELS, _decode_square

    assert size[0] * size[1] <= MAX_PIXELS
    b = BytesIO()
    Image.new("L", size).save(b, "PNG")
    assert len(b.getvalue()) < 100_000
    assert _decode_square(b.getvalue()).size == (512, 512)


def test_decode_elongated_takes_centre_square():
    from app.images import _decode_square

    src = Image.new("RGB", (800, 6000), "blue")
    src.paste("red", (0, 2600, 800, 3000))  # центральный квадрат 800x800 — это строки 2600–3400
    b = BytesIO()
    src.save(b, "PNG")
    img = _decode_square(b.getvalue())
    top, bottom = img.getpixel((256, 60)), img.getpixel((256, 450))
    assert top[0] > 200 and top[2] < 60 and bottom[2] > 200 and bottom[0] < 60


def test_decode_over_pixel_cap_is_invalid():
    from app.images import MAX_PIXELS, _decode_square

    side = int(MAX_PIXELS**0.5) + 100
    b = BytesIO()
    Image.new("1", (side, side)).save(b, "PNG")
    with pytest.raises(InvalidImage):
        _decode_square(b.getvalue())


def test_decode_48_megapixel_jpeg_ok():
    from app.images import _decode_square

    assert _decode_square(jpeg(8000, 6000)).size == (512, 512)


def test_decode_is_serialized(monkeypatch, tmp_path):
    import threading
    import time

    import app.images as images

    monkeypatch.setattr(settings, "media_dir", tmp_path)
    state = {"now": 0, "max": 0}
    guard = threading.Lock()
    real = images._decode_square

    def slow(data):
        with guard:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.15)
        try:
            return real(data)
        finally:
            with guard:
                state["now"] -= 1

    monkeypatch.setattr(images, "_decode_square", slow)
    data = jpeg(600, 600)
    threads = [threading.Thread(target=images.save_avatar, args=(i, data)) for i in range(1, 5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert state["max"] == 1
    assert len(list(tmp_path.glob("avatars/*/*.webp"))) == 4


def test_decode_transparent_png_gets_white_background():
    from app.images import _decode_square

    b = BytesIO()
    Image.new("RGBA", (800, 600), (255, 0, 0, 0)).save(b, "PNG")  # полностью прозрачная
    img = _decode_square(b.getvalue())
    assert img.mode == "RGB" and img.getpixel((256, 256)) == (255, 255, 255)

    b = BytesIO()
    p = Image.new("P", (800, 600), 0)
    p.putpalette([255, 0, 0] + [0] * 765)
    p.save(b, "PNG", transparency=0)  # прозрачность через палитру
    assert _decode_square(b.getvalue()).getpixel((256, 256)) == (255, 255, 255)


def test_decode_respects_exif_orientation():
    from app.images import _decode_square

    src = Image.new("RGB", (300, 200), "blue")
    src.paste("red", (0, 0, 150, 200))  # слева красный, справа синий
    exif = Image.Exif()
    exif[0x0112] = 6  # показывать повёрнутым на 90° по часовой: левая половина уходит вверх
    b = BytesIO()
    src.save(b, "JPEG", quality=95, exif=exif)
    img = _decode_square(b.getvalue())
    top, bottom = img.getpixel((256, 40)), img.getpixel((256, 470))
    assert top[0] > 200 and top[2] < 60 and bottom[2] > 200 and bottom[0] < 60


def test_teacher_can_edit_name_from_profile(client, db):
    teacher = make_user(db, role="teacher", login="teach")
    student = make_user(db, login="student")
    login_as(client, teacher.login)
    assert 'aria-label="Edit name"' in client.get("/profile").text
    assert client.post("/profile/name", data={"first_name": "", "last_name": "Stone"}).status_code == 400
    response = client.post("/profile/name", data={"first_name": " Mia ", "last_name": "Stone"})
    assert "Name updated" in response.text and "Mia Stone" in response.text
    login_as(client, student.login)
    assert 'aria-label="Edit name"' in client.get("/profile").text
    student_resp = client.post("/profile/name", data={"first_name": "Alex", "last_name": "Stone"})
    assert "Name updated" in student_resp.text and "Alex Stone" in student_resp.text


def test_user_can_edit_bio_and_visit_classmate_or_teacher_profile(client, db):
    from tests.factories import make_group, seed_filter

    seed_filter(db)
    teacher = make_user(db, role="teacher", login="teach", first_name="Mia", last_name="Stone")
    group = make_group(db, teacher, name="5A")
    alice = make_user(db, login="alice", group=group, first_name="Alice", last_name="Brown")
    bob = make_user(db, login="bob", group=group, first_name="Bob", last_name="Green")
    stranger = make_user(db, login="stranger", first_name="Dan", last_name="Gray")

    login_as(client, alice.login)
    upload(client, jpeg(600, 600))
    db.refresh(alice)

    assert client.post("/profile/bio", data={"bio": "Сука"}).status_code == 400
    assert client.post("/profile/bio", data={"bio": "x" * 301}).status_code == 400
    saved = client.post("/profile/bio", data={"bio": "  I love reading books.\n\n\nAnd cats!  "})
    assert saved.status_code == 200
    assert "About me updated" in saved.text and "I love reading books.\n\nAnd cats!" in saved.text

    # Self URL redirects to own profile.
    self_resp = client.get(f"/users/{alice.id}", follow_redirects=False)
    assert self_resp.status_code == 303 and self_resp.headers["location"] == "/profile"

    # Classmate sees avatar, name, bio, and no pets section when there are no pets.
    login_as(client, bob.login)
    profile_view = client.get(f"/users/{alice.id}")
    assert profile_view.status_code == 200
    assert "Alice Brown" in profile_view.text
    assert f'src="/media/{alice.avatar}"' in profile_view.text
    assert "I love reading books.\n\nAnd cats!" in profile_view.text
    assert "<h2>Pet" not in profile_view.text
    assert client.get(f"/media/{alice.avatar}").status_code == 200

    # Unrelated student cannot view profile or avatar.
    login_as(client, stranger.login)
    assert client.get(f"/users/{alice.id}").status_code == 404


def test_student_five_tab_nav_and_profile_sections(client, db):
    from app import pets
    from app.models import PetConfig, PetSpecies
    from tests.factories import make_group

    teacher = make_user(db, role="teacher", login="teach", first_name="Mia", last_name="Stone")
    group = make_group(db, teacher, name="5A")
    alice = make_user(db, login="alice", group=group, first_name="Alice", last_name="Brown")
    bob = make_user(db, login="bob", group=group, first_name="Bob", last_name="Green")
    cat = PetSpecies(code="cat", name="Кошечка", price=15, sort_order=1)
    db.add_all([cat, PetConfig(id=1)])
    alice.coin_balance = 20
    db.commit()
    pets.buy_pet(db, alice, cat.id, "Mochi")

    login_as(client, alice.login)
    profile_html = client.get("/profile").text
    # Student nav has 5 top-level tabs: Home, Chats, Ranking, Shop, Profile.
    for href in ('href="/"', 'href="/chat"', 'href="/ranking"', 'href="/shop"', 'href="/profile"'):
        assert href in profile_html
    assert '<span>Friends</span>' not in profile_html and '<span>Pets</span>' not in profile_html
    # Student profile contains bio, coins/stamps (link to /stamps), pets (clickable, no care button), friends, and settings.
    for expected in ("About me", "My pets", "Mochi", "Friends", "Mia Stone", "Bob Green", "Settings", "Change password", "20"):
        assert expected in profile_html
    assert "My stamps and activity" not in profile_html and "Care for pets" not in profile_html
    assert 'href="/stamps"' in profile_html and f'href="/pets#pet-' in profile_html
