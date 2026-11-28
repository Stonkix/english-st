"""The shop wallet and one-way stamp exchanges."""

from sqlalchemy.orm import Session

from app.models import StampTransaction, StampType, User
from app.stamps import AMOUNT_MAX, BALANCE_LOCK, StampError, balance_of, lock_balance


class CoinError(ValueError):
    pass


def free_shop(user: User) -> bool:
    return user.role in ("teacher", "admin")


def spend(user: User, cost: int) -> None:
    """Deduct coins after the caller locks the owner's balance."""
    if free_shop(user):
        return
    if user.coin_balance < cost:
        raise CoinError(f"You need {cost} coins and have {user.coin_balance}")
    user.coin_balance -= cost


def exchange(db: Session, student: User, stamp_type: StampType, quantity: int) -> int:
    if not stamp_type.coin_rate or not 1 <= quantity <= AMOUNT_MAX:
        raise StampError("Choose a stamp type and a valid quantity")
    with BALANCE_LOCK:
        lock_balance(db, student)
        have = balance_of(db, student.id, stamp_type.id)
        if have < quantity:
            raise StampError(f"You need {quantity} {stamp_type.display_name} stamps and have {have}")
        gain = stamp_type.coin_rate * quantity
        db.add(StampTransaction(
            student_id=student.id, stamp_type_id=stamp_type.id, amount=-quantity,
            reason="coins", comment=f"+{gain} {'coin' if gain == 1 else 'coins'}", actor_id=student.id,
        ))
        student.coin_balance += gain
        db.commit()
    return gain
