from app import stamps
from app.models import PetConfig, PetSpecies, StampType
from tests.factories import login_as, make_group, make_user


def _setup(db, balance=10):
    t = make_user(db, role="teacher", login="teach")
    g = make_group(db, t, name="5А")
    kid = make_user(db, login="kid", group=g)
    kid.coin_balance = balance
    db.commit()
    return t, g, kid


def test_retired_group_shop_and_orders_return_404(client, db):
    _, g, _ = _setup(db)
    login_as(client, "teach")
    assert client.get("/orders").status_code == 404
    assert client.get(f"/shop/groups/{g.id}").status_code == 404


def test_unified_stamp_and_coin_exchange_on_stamps_page(client, db):
    teacher, _, student = _setup(db, balance=0)
    common = StampType(name="Common", icon="star", color="yellow", coin_rate=1)
    rare = StampType(name="Rare", icon="gem", color="blue", coin_rate=10)
    legendary = StampType(name="Legendary", icon="crown", color="purple", coin_rate=25)
    db.add_all([common, rare, legendary])
    db.commit()
    for stamp in (common, rare, legendary):
        stamps.give(db, teacher, student, stamp.id, 1)

    login_as(client, student.login)
    assert client.get("/static/shop/coin.jpg").headers["content-type"] == "image/jpeg"
    for stamp, total in ((common, 1), (rare, 11), (legendary, 36)):
        url = f"/shop/coins/{stamp.id}/exchange"
        resp = client.post(url, data={"quantity": "1"}, follow_redirects=False)
        assert resp.status_code == 303 and resp.headers["location"] == "/stamps?coins=1#coins"
        assert f"<strong>{total}</strong>" in client.get("/stamps").text
        assert client.post(url, data={"quantity": "1"}).status_code == 400
        assert stamps.balance_of(db, student.id, stamp.id) == 0

    for page in ("/", "/stamps", "/profile", "/shop"):
        assert "36" in client.get(page).text and "coin.jpg" in client.get(page).text


def test_teacher_sees_free_shop_without_group_prizes(client, db):
    teacher, _, _ = _setup(db)
    db.add_all([PetSpecies(code="cat", name="Кошечка", price=15, sort_order=1), PetConfig(id=1)])
    db.commit()
    login_as(client, teacher.login)
    html = client.get("/shop").text
    assert "The shop is free for teachers." in html and "Cat" in html and "Pet food" in html
    assert "Prizes" not in html and "My requests" not in html


def test_shop_pet_carousel_starts_with_cat(client, db):
    _, _, student = _setup(db)
    db.query(PetSpecies).delete()
    db.add_all([
        PetSpecies(code="dog", name="Собачка", price=15, sort_order=1),
        PetSpecies(code="cat", name="Кошечка", price=15, sort_order=5),
    ])
    db.commit()
    login_as(client, student.login)
    html = client.get("/shop").text
    assert "data-pet-carousel" in html and "data-carousel-prev" in html and "data-carousel-next" in html
    assert html.index("<h3>Cat</h3>") < html.index("<h3>Dog</h3>")
