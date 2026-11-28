"""Launch the local role preview with a separate SQLite database."""

import os
from secrets import token_urlsafe

from app.preview_config import PREVIEW_BASE_URL, PREVIEW_DATABASE_URL, PREVIEW_DATA_DIR, PREVIEW_LOGINS


def seed_demo_accounts() -> None:
    from sqlalchemy import select

    from app.auth.passwords import hash_password
    from app.db import SessionLocal
    from app.models import Group, User

    with SessionLocal.begin() as db:
        teacher = db.scalar(select(User).where(User.login == PREVIEW_LOGINS["teacher"]))
        if teacher is None:
            teacher = User(
                login=PREVIEW_LOGINS["teacher"], role="teacher", first_name="Preview", last_name="Teacher",
                password_hash=hash_password(token_urlsafe(18)),
            )
            db.add(teacher)
            db.flush()
        student = db.scalar(select(User).where(User.login == PREVIEW_LOGINS["student"]))
        if student is None:
            group = Group(name="Preview class", teacher_id=teacher.id)
            db.add(User(
                login=PREVIEW_LOGINS["student"], role="student", first_name="Preview", last_name="Student",
                password_hash=hash_password(token_urlsafe(18)), group=group,
            ))
        else:
            group = student.group

        classmate_login = "preview-classmate"
        if group is not None and db.scalar(select(User.id).where(User.login == classmate_login)) is None:
            db.add(User(
                login=classmate_login, role="student", first_name="Alex", last_name="Taylor",
                password_hash=hash_password(token_urlsafe(18)), group=group,
            ))


def main() -> None:
    os.environ.update(
        DEBUG="true", LOCAL_PREVIEW="true", DATABASE_URL=PREVIEW_DATABASE_URL, BASE_URL=PREVIEW_BASE_URL,
        MEDIA_DIR=str(PREVIEW_DATA_DIR / "local-preview-media"),
    )

    import uvicorn
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config("alembic.ini"), "head")
    seed_demo_accounts()
    uvicorn.run("app.main:app", host="127.0.0.1", port=8010, proxy_headers=False)


if __name__ == "__main__":
    main()
