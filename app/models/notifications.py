from datetime import date, datetime

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.timeutil import utcnow


class PushSubscription(Base):
    """Подписка браузера на Web Push. Привязана к сессии: выход или её отзыв удаляют подписку."""

    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_hash: Mapped[str] = mapped_column(ForeignKey("sessions.token_hash", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(unique=True)  # адрес push-сервиса браузера (FCM, Mozilla, Apple, WNS)
    p256dh: Mapped[str]  # открытый ключ браузера (base64url)
    auth: Mapped[str]  # секрет шифрования (base64url)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class PetReminder(Base):
    """Отправленное напоминание о питомцах: одно на пользователя, день (по Москве) и время (midday | evening)."""

    __tablename__ = "pet_reminders"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True)
    slot: Mapped[str] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
