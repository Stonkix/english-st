"""Remember the group a student can be restored to."""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_context().dialect.name == "sqlite":
        # Preserve the users table and all rows that reference it.
        op.execute(
            "ALTER TABLE users ADD COLUMN removed_from_group_id INTEGER "
            "CONSTRAINT fk_users_removed_from_group_id REFERENCES groups(id)"
        )
    else:
        op.add_column("users", sa.Column("removed_from_group_id", sa.Integer(), nullable=True))
        op.create_foreign_key(
            "fk_users_removed_from_group_id", "users", "groups", ["removed_from_group_id"], ["id"],
        )
    op.create_index("ix_users_removed_from_group_id", "users", ["removed_from_group_id"])


def downgrade() -> None:
    op.drop_index("ix_users_removed_from_group_id", table_name="users")
    if op.get_context().dialect.name != "sqlite":
        op.drop_constraint("fk_users_removed_from_group_id", "users", type_="foreignkey")
    op.drop_column("users", "removed_from_group_id")
