# Импорт этого пакета регистрирует модели в Base.metadata
from app.models.accounts import AvatarHistory, Group, User
from app.models.chat import (
    BadWord,
    BadWordException,
    ChatMessage,
    ChatPin,
    ChatReaction,
    ChatReadMark,
    ChatRoom,
    ReplacementWord,
)
from app.models.pets import Pet, PetCare, PetConfig, PetFood, PetSpecies
from app.models.notifications import PetReminder, PushSubscription
from app.models.security import LoginAttempt, Session
# Group shop models (ShopItem, Order) were removed in migration 0020.
from app.models.stamps import ConversionRule, DailyReward, StampTransaction, StampType, StampVariant
from app.models.tasks import (
    LEVELS,
    QUESTION_TYPES,
    Assignment,
    Attempt,
    AttemptAnswer,
    DailySettings,
    GroupPool,
    GroupTopicQuota,
    Pool,
    Question,
    Test,
    TestQuestion,
    Topic,
)

__all__ = [
    "LEVELS",
    "QUESTION_TYPES",
    "Assignment",
    "Attempt",
    "AttemptAnswer",
    "AvatarHistory",
    "BadWord",
    "BadWordException",
    "ChatMessage",
    "ChatPin",
    "ChatReaction",
    "ChatReadMark",
    "ChatRoom",
    "ConversionRule",
    "DailyReward",
    "DailySettings",
    "Group",
    "GroupPool",
    "GroupTopicQuota",
    "LoginAttempt",
    "Pet",
    "PetCare",
    "PetConfig",
    "PetFood",
    "PetReminder",
    "PetSpecies",
    "Pool",
    "PushSubscription",
    "Question",
    "ReplacementWord",
    "Session",
    "StampTransaction",
    "StampType",
    "StampVariant",
    "Test",
    "TestQuestion",
    "Topic",
    "User",
]
