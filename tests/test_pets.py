from datetime import date, timedelta

import pytest

from app import pets
from app.models import Pet, PetCare, PetConfig, PetFood, PetSpecies, User
from tests.factories import make_user, seed_filter

DAY = date(2026, 10, 26)


def _setup(db, balance=100):
    db.query(PetSpecies).delete()
    db.query(PetConfig).delete()
    cat = PetSpecies(code="cat", name="Кошечка", price=15, sort_order=1)
    dog = PetSpecies(code="dog", name="Собачка", price=15, sort_order=2)
    db.add_all([cat, dog, PetConfig(id=1)])
    db.commit()
    make_user(db, role="teacher", login="teach")
    kid = make_user(db, login="kid")
    kid.coin_balance = balance
    db.commit()
    return kid, cat, dog


def test_buy_pet(db):
    kid, cat, dog = _setup(db, balance=20)
    pet = pets.buy_pet(db, kid, cat.id, "  Мурка ", today=DAY)
    assert (pet.name, pet.bought_on) == ("Мурка", DAY)
    assert kid.coin_balance == 5
    with pytest.raises(pets.PetError, match="already have"):
        pets.buy_pet(db, kid, cat.id, "Вторая")
    with pytest.raises(pets.PetError, match="need 15"):
        pets.buy_pet(db, kid, dog.id, "Шарик")
    assert db.query(Pet).count() == 1


def test_pet_name_rules(db):
    seed_filter(db)
    kid, cat, dog = _setup(db)
    for bad, msg in (("  ", "Choose a name"), ("x" * 21, "at most"), ("Сука", "Choose a different name")):
        with pytest.raises(pets.PetError, match=msg):
            pets.buy_pet(db, kid, cat.id, bad)
    dog.is_active = False
    db.commit()
    with pytest.raises(pets.PetError, match="not available in the shop"):
        pets.buy_pet(db, kid, dog.id, "Шарик")


def test_buy_food_pack_and_limit(db):
    kid, cat, dog = _setup(db, balance=10)
    assert pets.buy_food(db, kid, 3) == 30
    assert kid.coin_balance == 7
    with pytest.raises(pets.PetError, match="up to 50 portions and already have 30"):
        pets.buy_food(db, kid, 3)
    assert pets.buy_food(db, kid, 2) == 50
    with pytest.raises(pets.PetError):
        pets.buy_food(db, kid, 0)


def test_feed_twice_and_clean_once(db):
    kid, cat, dog = _setup(db)
    pet = pets.buy_pet(db, kid, cat.id, "Мурка", today=DAY)
    with pytest.raises(pets.PetError, match="out of food"):
        pets.feed(db, kid, pet.id, today=DAY)
    pets.buy_food(db, kid, 1)
    pets.feed(db, kid, pet.id, today=DAY)
    pets.feed(db, kid, pet.id, today=DAY)
    with pytest.raises(pets.PetError, match="already had enough food"):
        pets.feed(db, kid, pet.id, today=DAY)
    assert pets.food(db, kid.id) == 8
    pets.clean(db, kid, pet.id, today=DAY)
    with pytest.raises(pets.PetError, match="already cleaned up"):
        pets.clean(db, kid, pet.id, today=DAY)
    status = pets.statuses(db, kid.id, today=DAY)[0]
    assert status.done and status.feedings == 2
    other = make_user(db, login="other")
    with pytest.raises(pets.PetError, match="not found"):
        pets.feed(db, other, pet.id, today=DAY)


def _care(db, pet, day, feedings=2, cleaned=True):
    db.add(PetCare(pet_id=pet.id, day=day, feedings=feedings, cleaned=cleaned))
    db.commit()


def test_runs_away_after_three_days_without_care(db):
    kid, cat, dog = _setup(db)
    pet = pets.buy_pet(db, kid, cat.id, "Мурка", today=DAY)
    _care(db, pet, DAY + timedelta(days=1))  # полный уход
    _care(db, pet, DAY + timedelta(days=2), feedings=1)  # не докормили — день «без ухода»
    # 3-й и 4-й дни — ничего
    status = pets.statuses(db, kid.id, today=DAY + timedelta(days=4))[0]
    assert status.neglected == 2 and status.days_left == 1
    assert pets.check_runaways(db, kid.id, today=DAY + timedelta(days=5)) == [pet]
    db.refresh(pet)
    assert pet.ran_away_on == DAY + timedelta(days=5)
    assert pets.statuses(db, kid.id, today=DAY + timedelta(days=5)) == []
    with pytest.raises(pets.PetError, match="ran away"):
        pets.feed(db, kid, pet.id, today=DAY + timedelta(days=5))
    # можно завести снова
    assert pets.buy_pet(db, kid, cat.id, "Мурка 2", today=DAY + timedelta(days=5)).ran_away_on is None


def test_purchase_day_is_free_and_config_days(db):
    kid, cat, dog = _setup(db)
    pet = pets.buy_pet(db, kid, cat.id, "Мурка", today=DAY)
    assert pets.neglected_days(db, pet, DAY + timedelta(days=1), 3) == 0  # день покупки не считается
    db.get(PetConfig, 1).runaway_days = 1
    db.commit()
    assert pets.check_runaways(db, kid.id, today=DAY + timedelta(days=2)) == [pet]


def test_several_pets_share_food(db):
    kid, cat, dog = _setup(db)
    a = pets.buy_pet(db, kid, cat.id, "Мурка", today=DAY)
    b = pets.buy_pet(db, kid, dog.id, "Шарик", today=DAY)
    db.add(PetFood(student_id=kid.id, portions=3))
    db.commit()
    pets.feed(db, kid, a.id, today=DAY)
    pets.feed(db, kid, b.id, today=DAY)
    pets.feed(db, kid, b.id, today=DAY)
    with pytest.raises(pets.PetError, match="out of food"):
        pets.feed(db, kid, a.id, today=DAY)
    assert [s.feedings for s in pets.statuses(db, kid.id, today=DAY)] == [1, 2]


# ---------- маршруты ----------

from tests.factories import login_as  # noqa: E402


def test_shop_buy_pet_and_food_then_care(client, db):
    kid, cat, dog = _setup(db, balance=20)
    login_as(client, "kid")
    page = client.get("/shop").text
    assert "Cat" in page and "Pet food" in page
    r = client.post(f"/shop/pets/{cat.id}/buy", data={"name": "Мурка"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/pets?ok=new"
    assert "Already adopted" in client.get("/shop").text
    r = client.post(f"/shop/pets/{dog.id}/buy", data={"name": "Шарик"})
    assert r.status_code == 400 and "You need" in r.text
    assert client.post("/shop/food", data={"packs": "2"}, follow_redirects=False).status_code == 303
    pet = db.query(Pet).one()
    home = client.get("/").text
    assert "Your pets need care" in home and "Мурка: feed (0 out of 2), clean up" in home
    client.post(f"/pets/{pet.id}/feed")
    client.post(f"/pets/{pet.id}/feed")
    assert "already had enough food" in client.post(f"/pets/{pet.id}/feed").text
    client.post(f"/pets/{pet.id}/clean")
    page = client.get("/pets").text
    assert "Care complete for today!" in page and "Food: <strong>18</strong>" in page
    assert "Your pets need care" not in client.get("/").text


def test_pet_care_is_owner_only(client, db):
    kid, cat, dog = _setup(db)
    pet = pets.buy_pet(db, kid, cat.id, "Мурка")
    make_user(db, login="other")
    login_as(client, "other")
    assert "Pet not found" in client.post(f"/pets/{pet.id}/feed").text
    client.post("/logout")
    login_as(client, "teach")
    assert client.get("/pets", follow_redirects=False).status_code == 200


def test_runaway_shown_on_home(client, db):
    from app.timeutil import moscow_today
    kid, cat, dog = _setup(db)
    pet = pets.buy_pet(db, kid, cat.id, "Мурка", today=moscow_today() - timedelta(days=5))
    login_as(client, "kid")
    assert "Мурка ran away!" in client.get("/").text
    db.refresh(pet)
    assert pet.ran_away_on == moscow_today()
    assert "ran away" in client.get("/pets").text


def test_teacher_adopts_and_feeds_for_free_and_student_can_visit(client, db):
    from tests.factories import make_group

    student, cat, _ = _setup(db)
    teacher = db.query(User).filter_by(login="teach").one()
    group = make_group(db, teacher, name="5A")
    student.group_id = group.id
    outsider = make_user(db, login="outsider")
    db.commit()

    login_as(client, "teach")
    assert "Free" in client.get("/shop").text
    assert client.post(f"/shop/pets/{cat.id}/buy", data={"name": "Mochi"}, follow_redirects=False).status_code == 303
    assert client.post("/shop/food", data={"packs": "1"}, follow_redirects=False).status_code == 303
    pet = db.query(Pet).one()
    assert client.post(f"/pets/{pet.id}/feed", follow_redirects=False).status_code == 303
    assert client.post(f"/pets/{pet.id}/clean", follow_redirects=False).status_code == 303
    pets_html = client.get("/pets").text
    assert "Mochi" in pets_html and "Visit pets" not in pets_html

    login_as(client, student.login)
    assert client.get("/pets/visits").status_code == 404
    assert client.get(f"/pets/visit/{pet.student_id}").status_code == 404
    url = f"/users/{pet.student_id}"
    assert url in client.get("/friends").text
    visit = client.get(url)
    assert "Mochi" in visit.text and f"/pets/{pet.id}/feed" not in visit.text
    assert "Pet not found" in client.post(f"/pets/{pet.id}/feed").text
    assert "Pet not found" in client.post(f"/pets/{pet.id}/clean").text

    login_as(client, outsider.login)
    assert client.get(url).status_code == 404


def test_admin_pet_settings(client, db):
    kid, cat, dog = _setup(db)
    make_user(db, role="admin", login="adm")
    login_as(client, "adm")
    assert "Cat" in client.get("/school/pets").text
    data = {"food_pack_price": "2", "food_pack_size": "5", "food_max": "40", "runaway_days": "4",
            f"price_{cat.id}": "20", f"active_{cat.id}": "1", f"price_{dog.id}": "25"}
    assert client.post("/school/pets", data=data, follow_redirects=False).status_code == 303
    cfg = db.get(PetConfig, 1)
    db.refresh(cfg)
    db.refresh(cat)
    db.refresh(dog)
    assert (cfg.food_pack_price, cfg.food_pack_size, cfg.food_max, cfg.runaway_days) == (2, 5, 40, 4)
    assert (cat.price, cat.is_active, dog.price, dog.is_active) == (20, True, 25, False)
    assert "must fit" in client.post("/school/pets", data={**data, "food_max": "3"}).text
    assert "Use these ranges" in client.post("/school/pets", data={**data, "runaway_days": "0"}).text
