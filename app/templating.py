import time

from fastapi.templating import Jinja2Templates

from app.auth.passwords import RULE_TEXT
from app.config import BASE_DIR, settings
from app.pets import image_url as pet_image
from app.push import public_key as push_public_key
from app.stamps import icon_url, tint, tx_picture, variant_url
from app.timeutil import moscow_str

templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")

def avatar_url(user) -> str | None:
    """Адрес фото (его отдаёт app/routes/media.py с проверкой прав) или None — тогда рисуем инициалы."""
    return f"/media/{user.avatar}" if user is not None and user.avatar else None


templates.env.filters["avatar_url"] = avatar_url
templates.env.filters["msk"] = moscow_str
templates.env.filters["stamp_icon"] = icon_url
templates.env.filters["stamp_tint"] = tint
templates.env.filters["tx_picture"] = tx_picture
templates.env.filters["variant_url"] = variant_url
templates.env.filters["pet_image"] = pet_image
templates.env.globals.update(
    settings=settings,
    password_rules=RULE_TEXT,  # для partials/password_rules.html
    push_public_key=push_public_key,
    static_v=int(time.time()),  # сброс кэша статики при каждом рестарте
)
