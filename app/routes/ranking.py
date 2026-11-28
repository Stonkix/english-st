from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session as DbSession

from app.auth.deps import require_user
from app.db import get_db
from app.models import User
from app.params import MAX_ID
from app.results import ranked_students
from app.routes.teacher import groups_for_staff, own_group
from app.templating import templates

router = APIRouter()


@router.get("/ranking")
def ranking(
    request: Request,
    group_id: Annotated[int | None, Query(ge=1, le=MAX_ID)] = None,
    user: User = Depends(require_user),
    db: DbSession = Depends(get_db),
):
    groups = []
    if user.role == "student":
        group = user.group
    else:
        groups = groups_for_staff(db, user)
        group = own_group(db, user, group_id) if group_id is not None else next(iter(groups), None)
    return templates.TemplateResponse(request, "ranking.html", {
        "user": user,
        "groups": groups,
        "group": group,
        "rows": ranked_students(db, group.id) if group is not None else [],
    })
