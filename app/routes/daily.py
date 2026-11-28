"""Ученик: главная с заданием на сегодня, плеер задания и экран результата."""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DbSession

from app.auth.deps import home_for, require_role, require_user
from app.daily import (
    AttemptFinished,
    active_attempt,
    NoAttemptsLeft,
    NothingToday,
    check_pair,
    finish_if_complete,
    progress,
    seed_for,
    settings_for,
    start_or_resume,
    submit_answer,
    todays_source,
    todays_status,
)
from app import pets, stamps
from app.db import get_db
from app.models import Attempt, StampTransaction, User
from app.params import MAX_ID, Id, form_int
from app.questions import public_view
from app.templating import templates
from app.timeutil import moscow_today

router = APIRouter()

student_only = require_role("student")

# JSON-адреса плеера: ошибки здесь отдаются JSON, а не HTML-страницей (см. main.py)
JSON_PATHS = {"/daily/answer", "/daily/pair"}


class AnswerIn(BaseModel):
    attempt_id: int = Field(ge=1, le=MAX_ID)
    question_id: int = Field(ge=1, le=MAX_ID)
    answer: dict


class PairIn(BaseModel):
    attempt_id: int = Field(ge=1, le=MAX_ID)
    question_id: int = Field(ge=1, le=MAX_ID)
    left: int = Field(ge=0, le=MAX_ID)
    right: int = Field(ge=0, le=MAX_ID)


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _own_attempt(db: DbSession, student: User, attempt_id: int) -> Attempt | None:
    attempt = db.get(Attempt, attempt_id)
    return attempt if attempt is not None and attempt.student_id == student.id else None


def _home_page(request: Request, db: DbSession, user: User, notice: str | None = None):
    status = todays_status(db, user)
    left = max(0, status["max_attempts"] - status["attempts_used"])
    rewards = []
    if status["state"] != "none" and user.group_id:
        source = todays_source(db, user, moscow_today())
        rewards = stamps.rewards_for(db, user.group_id, source.test_id if source and source.source == "test" else None)
    context = {
        "user": user, "status": status, "left": left, "notice": notice, "balances": stamps.balances(db, user.id),
        "stamp_notices": stamps.recent_notices(db, user.id),
        "rewards": [r for r in rewards if r.stamp_type.is_active],
        "pet_todo": [p for p in pets.statuses(db, user.id) if not p.done],  # заодно проверяет, не убежал ли кто
        "pets_gone": pets.runaways(db, user.id, moscow_today()),
    }
    return templates.TemplateResponse(request, "student/home.html", context)


NO_ATTEMPTS = "You’re out of attempts for today. Come back tomorrow!"


@router.get("/")
def home(request: Request, limit: str | None = None, user: User = Depends(require_user), db: DbSession = Depends(get_db)):
    if user.role != "student":
        return RedirectResponse(home_for(user), status_code=303)
    return _home_page(request, db, user, NO_ATTEMPTS if limit is not None else None)


@router.post("/daily/start")
def start(user: User = Depends(student_only), db: DbSession = Depends(get_db)):
    try:
        start_or_resume(db, user)
    except NoAttemptsLeft:
        return RedirectResponse("/?limit=1", status_code=303)
    except NothingToday:
        return RedirectResponse("/", status_code=303)
    return RedirectResponse("/daily/play", status_code=303)


@router.get("/daily/play")
def play(request: Request, user: User = Depends(student_only), db: DbSession = Depends(get_db)):
    attempt = active_attempt(db, user)
    if attempt is None:
        return RedirectResponse("/", status_code=303)
    if finish_if_complete(db, attempt):  # оставшиеся вопросы удалены — попытка закончена
        return RedirectResponse(f"/daily/result/{attempt.id}", status_code=303)
    seed = seed_for(user.id, attempt.date)
    shuffle = settings_for(db, user.group_id).shuffle_options if user.group_id else True
    live, index = progress(db, attempt)
    data = {
        "attempt_id": attempt.id,
        "index": index,
        "questions": [public_view(q, seed, shuffle) for q in live],
        # уже собранные пары match_pairs: после обновления страницы плеер покажет их собранными
        "matched": attempt.pair_matched or {},
    }
    # меню не показываем (user в шаблон не передаём): плеер на весь экран
    return templates.TemplateResponse(request, "student/player.html", {"data": data})


@router.post("/daily/answer")
def answer(body: AnswerIn, user: User = Depends(student_only), db: DbSession = Depends(get_db)):
    attempt = _own_attempt(db, user, body.attempt_id)
    if attempt is None:
        return _error(404, "Attempt not found")
    try:
        return submit_answer(db, attempt, body.question_id, body.answer)
    except AttemptFinished:
        return _error(409, "This attempt is already complete")
    except ValueError:
        return _error(409, "This is not the current question")


@router.post("/daily/pair")
def pair(body: PairIn, user: User = Depends(student_only), db: DbSession = Depends(get_db)):
    attempt = _own_attempt(db, user, body.attempt_id)
    if attempt is None:
        return _error(404, "Attempt not found")
    try:
        return {"ok": check_pair(db, attempt, body.question_id, body.left, body.right)}
    except AttemptFinished:
        return _error(409, "This attempt is already complete")
    except ValueError:
        return _error(409, "This is not the current question")


@router.get("/daily/result/{attempt_id}")
def result(attempt_id: Id, request: Request, user: User = Depends(student_only), db: DbSession = Depends(get_db)):
    attempt = _own_attempt(db, user, attempt_id)
    if attempt is None:
        return templates.TemplateResponse(request, "404.html", {"user": user}, status_code=404)
    if attempt.finished_at is None:
        return RedirectResponse("/daily/play", status_code=303)
    status = todays_status(db, user)
    can_retry = attempt.date == moscow_today() and status["state"] == "done" and status["attempts_used"] < status["max_attempts"]
    awarded = stamps.awarded_for(db, attempt.id)
    context = {"attempt": attempt, "streak": status["streak"], "can_retry": can_retry, "awarded": awarded}
    return templates.TemplateResponse(request, "student/result.html", context)


def stamps_page(
    request: Request, db: DbSession, user: User, got=None, coins_ok: bool = False, error: str | None = None,
):
    balances = stamps.balances(db, user.id)
    context = {
        "user": user,
        "balances": balances,
        "coin_balances": [b for b in balances if b.stamp_type.coin_rate],
        "exchange_max": stamps.AMOUNT_MAX,
        "have": {b.stamp_type.id: b.amount for b in balances},
        "rules": stamps.exchange_rules(db),
        "collection": stamps.collection(db, user.id),
        "rows": stamps.history(db, user.id, limit=100),
        "describe": stamps.describe,
        "got": got,
        "coins_ok": coins_ok,
        "error": error,
    }
    return templates.TemplateResponse(request, "student/stamps.html", context, status_code=400 if error else 200)


@router.get("/stamps")
def my_stamps(
    request: Request, got: int | None = None, coins: str = "",
    user: User = Depends(student_only), db: DbSession = Depends(get_db),
):
    """got — id начисления после обмена: показать, какая рисовка выпала (только своё)."""
    tx = db.get(StampTransaction, got) if got and 0 < got <= MAX_ID else None
    if tx is not None and (tx.student_id != user.id or tx.amount <= 0):
        tx = None
    return stamps_page(request, db, user, got=tx, coins_ok=coins == "1")


@router.post("/stamps/exchange")
def exchange(
    request: Request,
    rule_id: str = Form(""),
    times: str = Form("1"),
    user: User = Depends(student_only),
    db: DbSession = Depends(get_db),
):
    try:
        tx = stamps.exchange(db, user, form_int(rule_id, 1) or 0, form_int(times, 1, stamps.EXCHANGE_TIMES_MAX) or 0)
    except stamps.StampError as exc:
        return stamps_page(request, db, user, error=str(exc))
    return RedirectResponse(f"/stamps?got={tx.id}", status_code=303)
