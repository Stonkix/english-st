"""Convert shop prices to coins while keeping the original currency of old orders."""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

RATES = {"Обычный": 1, "Common": 1, "Редкий": 10, "Rare": 10, "Легендарный": 25, "Legendary": 25}


def upgrade() -> None:
    op.add_column("users", sa.Column(
        "coin_balance", sa.BigInteger(), sa.CheckConstraint("coin_balance >= 0", name="ck_users_coin_balance"),
        server_default=sa.text("0"), nullable=False,
    ))
    op.add_column("stamp_types", sa.Column("coin_rate", sa.Integer()))
    types = sa.table("stamp_types", sa.column("name"), sa.column("coin_rate"))
    op.execute(types.update().where(types.c.name.in_(RATES)).values(coin_rate=sa.case(RATES, value=types.c.name)))

    # A legacy custom stamp price falls back to one coin per stamp.
    op.execute(sa.text("""
        UPDATE shop_items SET price_amount = price_amount * COALESCE(
            (SELECT coin_rate FROM stamp_types WHERE id = shop_items.price_type_id), 1)
    """))
    op.execute(sa.text("""
        UPDATE pet_species SET price = price * COALESCE(
            (SELECT stamp_types.coin_rate FROM pet_config JOIN stamp_types ON stamp_types.id = pet_config.price_type_id
             WHERE pet_config.id = 1), 1)
    """))
    op.execute(sa.text("""
        UPDATE pet_config SET food_pack_price = food_pack_price * COALESCE(
            (SELECT coin_rate FROM stamp_types WHERE id = pet_config.price_type_id), 1)
    """))

    with op.batch_alter_table("shop_items") as batch:
        batch.drop_column("price_type_id")
    with op.batch_alter_table("pet_config") as batch:
        batch.drop_column("price_type_id")
    with op.batch_alter_table("orders") as batch:
        batch.alter_column("price_type_id", existing_type=sa.Integer(), nullable=True)


def downgrade() -> None:
    raise RuntimeError("The original shop prices cannot be reconstructed. Restore a pre-upgrade backup instead.")
