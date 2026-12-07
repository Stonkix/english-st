from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.preview_config import PREVIEW_BASE_URL, PREVIEW_DATABASE_URL

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    debug: bool = False
    local_preview: bool = False
    base_url: str = "http://127.0.0.1:8002"  # без слеша в конце; с ним сверяется Origin
    secret_key: str = "change-me"
    database_url: str = f"sqlite:///{(BASE_DIR / 'data' / 'site.db').as_posix()}"
    media_dir: Path = BASE_DIR / "media"
    # Web Push (VAPID). Ключи выдаёт `python -m app.cli vapid-keys`; без них push выключен, всплывашки на сайте работают
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = ""  # mailto: или https-адрес владельца; по умолчанию BASE_URL
    pet_reminders: bool = True  # фоновые напоминания о питомцах (12:00 и 19:00 по Москве)

    @property
    def push_enabled(self) -> bool:
        return bool(self.vapid_public_key.strip() and self.vapid_private_key.strip())

    @property
    def preview_enabled(self) -> bool:
        return (
            self.debug and self.local_preview
            and self.database_url == PREVIEW_DATABASE_URL and self.base_url == PREVIEW_BASE_URL
        )


settings = Settings()
