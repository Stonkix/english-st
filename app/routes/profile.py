"""Профиль: фото, имя, раздел «Обо мне», смена пароля и просмотр профилей."""

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session as DbSession

from app import pets, push, stamps
from app.accounts import bio_errors, clean_bio, name_errors
from app.auth.deps import require_role, require_user
from app.auth.passwords import check_password, hash_password, new_password_errors
from app.auth.sessions import COOKIE_NAME, revoke_user_sessions
from app.avatars import BAD_IMAGE, avatar_locked, lock_message, read_photo, replace_avatar, student_remove_avatar
from app.db import get_db
from app.images import InvalidImage
from app.models import User
from app.params import Id
from app.social import can_message, can_visit, friends, groups_for_chat
from app.templating import templates
from app.timeutil import moscow_today

router = APIRouter()

WRONG_CURRENT = "Incorrect current password"
SAME_PASSWORD = "Choose a password different from your current one"


def _page(request: Request, user: User, status: int = 200, db: DbSession | None = None, **context):
    lock = lock_message(user) if user.role == "student" else None  # запрет касается только учеников
    if db is not None:
        groups = groups_for_chat(db, user)
        if user.role == "student":
            context.setdefault("balances", stamps.balances(db, user.id))
        context.setdefault("pet_statuses", pets.statuses(db, user.id))
        context.setdefault("friends_list", friends(db, user, groups))
        context.setdefault("has_group", bool(groups))
    context.setdefault("push_enabled", push.enabled())
    context.setdefault("push_public_key", push.public_key())
    return templates.TemplateResponse(request, "profile.html", {"user": user, "avatar_lock": lock, **context}, status_code=status)


@router.get("/profile")
def profile(
    request: Request, name: str = "", bio: str = "", notifications: str = "",
    user: User = Depends(require_user), db: DbSession = Depends(get_db),
):
    return _page(
        request, user, db=db,
        name_saved=name == "saved", bio_saved=bio == "saved", notifications_saved=notifications == "saved",
    )


@router.get("/users/{user_id}")
def user_profile(user_id: Id, request: Request, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    if user_id == user.id:
        return RedirectResponse("/profile", status_code=303)
    owner = db.get(User, user_id)
    if owner is None or not can_visit(user, owner):
        raise HTTPException(404)
    today, limit = moscow_today(), pets.config(db).runaway_days
    visible_pets = [pet for pet in pets.living_pets(db, owner.id) if pets.neglected_days(db, pet, today, limit) < limit]
    return templates.TemplateResponse(request, "user_profile.html", {
        "user": user,
        "owner": owner,
        "pets": visible_pets,
        "can_message": can_message(user, owner),
    })


@router.post("/profile/name")
def change_name(
    request: Request, first_name: str = Form(""), last_name: str = Form(""),
    user: User = Depends(require_role("teacher")), db: DbSession = Depends(get_db),
):
    first_name, last_name = first_name.strip(), last_name.strip()
    errors = name_errors(first_name, last_name, db)
    if errors:
        return _page(request, user, 400, db=db, name_errors=errors, first_name=first_name, last_name=last_name)
    user.first_name, user.last_name = first_name, last_name
    db.commit()
    return RedirectResponse("/profile?name=saved", status_code=303)


@router.post("/profile/bio")
def change_bio(
    request: Request, bio: str = Form(""),
    user: User = Depends(require_user), db: DbSession = Depends(get_db),
):
    cleaned = clean_bio(bio)
    errors = bio_errors(cleaned, db)
    if errors:
        return _page(request, user, 400, db=db, bio_errors=errors, bio_value=cleaned)
    user.bio = cleaned
    db.commit()
    return RedirectResponse("/profile?bio=saved#bio", status_code=303)


@router.post("/profile/password")
def change_password(
    request: Request,
    current: str = Form(""),
    new: str = Form(""),
    repeat: str = Form(""),
    user: User = Depends(require_user),
    db: DbSession = Depends(get_db),
):
    if not check_password(current, user.password_hash):
        return _page(request, user, db=db, password_errors=[WRONG_CURRENT])
    new, repeat = new.strip(), repeat.strip()
    errors = new_password_errors(new, repeat)
    if new == current.strip():
        errors.append(SAME_PASSWORD)
    if errors:
        return _page(request, user, db=db, password_errors=errors)

    user.password_hash = hash_password(new)
    # чужие сессии завершаем (вдруг пароль узнал кто-то ещё); хеш и отзыв сессий — одним коммитом
    revoke_user_sessions(db, user.id, keep_token=request.cookies.get(COOKIE_NAME))
    return _page(request, user, db=db, password_ok=True)


def _is_locked(user: User) -> bool:
    """Запрет учителя действует только на ученика; проверка на сервере, не только скрытые формы."""
    return user.role == "student" and avatar_locked(user)


@router.post("/profile/avatar")
def upload_avatar(
    request: Request,
    photo: UploadFile | None = File(None),
    user: User = Depends(require_user),
    db: DbSession = Depends(get_db),
):
    if _is_locked(user):  # страница была открыта до запрета: показываем профиль с причиной, а не голую ошибку
        return _page(request, user, 403, db=db)
    try:
        replace_avatar(db, user, read_photo(photo))
    except InvalidImage:
        return _page(request, user, db=db, avatar_error=BAD_IMAGE)
    return RedirectResponse("/profile", status_code=303)


@router.post("/profile/avatar/delete")
def delete_avatar(request: Request, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    if _is_locked(user):
        return _page(request, user, 403, db=db)
    student_remove_avatar(db, user)  # прежнее фото сохраняется для учителя
    return RedirectResponse("/profile", status_code=303)
