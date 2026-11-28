"""Магазин: питомцы и корм (покупки за монеты; учителям и админам бесплатно). Заявки и призы группы удалены в миграции 0020."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session as DbSession

from app import coins, pets, stamps
from app.auth.deps import require_role
from app.db import get_db
from app.models import StampType, User
from app.params import Id, form_int
from app.routes.daily import stamps_page
from app.templating import templates

router = APIRouter()
student_only = require_role("student")
shop_user = require_role("student", "teacher")

OK_MESSAGES = {"food": "Food purchased!"}


def shop_page(request: Request, db: DbSession, user: User, error: str | None = None, ok: str | None = None):
    free = coins.free_shop(user)
    pets.check_runaways(db, user.id)
    context = {
        "user": user,
        "balances": [] if free else stamps.balances(db, user.id),
        "free_shop": free,
        "error": error,
        "ok": ok,
        "pet_cfg": pets.config(db),
        "species": pets.species_list(db),
        "owned_species": {p.species_id for p in pets.living_pets(db, user.id)},
        "food": pets.food(db, user.id),
        "packs_max": pets.PACKS_MAX,
    }
    return templates.TemplateResponse(request, "shop/student.html", context, status_code=400 if error else 200)


@router.get("/shop")
def view_shop(request: Request, ok: str = "", user: User = Depends(shop_user), db: DbSession = Depends(get_db)):
    return shop_page(request, db, user, ok=OK_MESSAGES.get(ok))


@router.post("/shop/coins/{stamp_type_id}/exchange")
def exchange_coins(
    stamp_type_id: Id,
    request: Request,
    quantity: str = Form("1"),
    user: User = Depends(student_only),
    db: DbSession = Depends(get_db),
):
    stamp_type = db.get(StampType, stamp_type_id)
    if stamp_type is None or not stamp_type.coin_rate:
        raise HTTPException(404)
    try:
        coins.exchange(db, user, stamp_type, form_int(quantity, 1, stamps.AMOUNT_MAX) or 0)
    except stamps.StampError as exc:
        db.rollback()
        return stamps_page(request, db, user, error=str(exc))
    return RedirectResponse("/stamps?coins=1#coins", status_code=303)
