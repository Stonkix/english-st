import pytest

from app import coins, stamps
from app.models import StampType
from tests.factories import make_user


def _setup(db, balance=0):
    t = make_user(db, role="teacher", login="teach")
    kid = make_user(db, login="kid")
    kid.coin_balance = balance
    common = StampType(name="Common", icon="star", color="yellow", coin_rate=1)
    rare = StampType(name="Rare", icon="gem", color="blue", coin_rate=10)
    custom = StampType(name="Custom", icon="heart", color="red", coin_rate=None)
    db.add_all([common, rare, custom])
    db.commit()
    return t, kid, common, rare, custom


def test_exchange_stamps_for_coins_and_spend(db):
    t, kid, common, rare, custom = _setup(db)
    stamps.give(db, t, kid, common.id, 3)
    stamps.give(db, t, kid, rare.id, 2)
    stamps.give(db, t, kid, custom.id, 5)

    assert coins.exchange(db, kid, common, 2) == 2
    assert coins.exchange(db, kid, rare, 1) == 10
    assert kid.coin_balance == 12
    assert stamps.balance_of(db, kid.id, common.id) == 1
    assert stamps.balance_of(db, kid.id, rare.id) == 1

    with pytest.raises(stamps.StampError, match="Choose a stamp type"):
        coins.exchange(db, kid, custom, 1)
    with pytest.raises(stamps.StampError, match="need 5 Common"):
        coins.exchange(db, kid, common, 5)

    coins.spend(kid, 7)
    assert kid.coin_balance == 5
    with pytest.raises(coins.CoinError, match="need 6 coins and have 5"):
        coins.spend(kid, 6)

    coins.spend(t, 999)
    assert t.coin_balance == 0
