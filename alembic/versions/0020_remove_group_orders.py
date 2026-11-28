"""Remove group shop prizes and orders tables (feature retired)."""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("stamp_transactions") as batch:
        batch.drop_column("order_id")
    op.drop_table("orders")
    op.drop_table("shop_items")


def downgrade() -> None:
    raise RuntimeError("Removed group shop prizes and orders cannot be reconstructed.")
