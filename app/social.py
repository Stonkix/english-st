"""Contacts and profile visibility follow active group membership."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.access import can_view_avatar
from app.models import Group, User


def groups_for_chat(db: Session, user: User) -> list[Group]:
    stmt = select(Group).order_by(Group.name, Group.id)
    if user.role == "student":
        stmt = stmt.where(Group.id == user.group_id)
    elif user.role == "teacher":
        stmt = stmt.where(Group.teacher_id == user.id)
    return list(db.scalars(stmt))


def can_visit(viewer: User, owner: User) -> bool:
    return (
        viewer.id != owner.id
        and owner.is_active
        and owner.role in ("student", "teacher", "admin")
        and can_view_avatar(viewer, owner)
    )


def can_message(viewer: User, target: User) -> bool:
    if viewer.id == target.id or not target.is_active:
        return False
    if viewer.role == "student":
        return viewer.group is not None and target.id == viewer.group.teacher_id
    if target.role != "student" or target.group is None:
        return False
    return viewer.role == "admin" or target.group.teacher_id == viewer.id


def friends(db: Session, user: User, groups: list[Group]) -> list[User]:
    students = list(db.scalars(select(User).where(
        User.role == "student", User.is_active.is_(True), User.id != user.id,
        User.group_id.in_([group.id for group in groups]),
    ).order_by(User.last_name, User.first_name, User.id)))
    if user.role == "student" and groups and groups[0].teacher.is_active:
        return [groups[0].teacher, *students]
    return students
