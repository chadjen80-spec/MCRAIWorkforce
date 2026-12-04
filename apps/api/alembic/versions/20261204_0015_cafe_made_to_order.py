"""cafe made to order

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-04 09:52:54.394375
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing orders get empty options/note/allergy, so nothing about them changes.
    op.create_table(
        "cafe_option_groups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("multi", sa.Boolean(), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("sort", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_cafe_option_group_org_name"),
    )
    with op.batch_alter_table("cafe_option_groups", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_cafe_option_groups_organization_id"), ["organization_id"], unique=False)

    op.create_table(
        "cafe_shop_settings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("promptpay_name", sa.String(length=128), nullable=False),
        sa.Column("promptpay_qr", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.String(length=320), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", name="uq_cafe_shop_settings_org"),
    )
    op.create_table(
        "cafe_carts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("seat_id", sa.Uuid(), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("pending", sa.JSON(), nullable=True),
        sa.Column("allergy", sa.String(length=200), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["seat_id"], ["cafe_seats.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "seat_id", name="uq_cafe_cart_org_seat"),
    )
    with op.batch_alter_table("cafe_carts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_cafe_carts_organization_id"), ["organization_id"], unique=False)

    op.create_table(
        "cafe_options",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("aliases", sa.JSON(), nullable=False),
        sa.Column("alias_notes", sa.JSON(), nullable=False),
        sa.Column("price_delta", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("available", sa.Boolean(), nullable=False),
        sa.Column("sort", sa.Integer(), nullable=False),
        sa.CheckConstraint("price_delta >= 0", name="ck_cafe_option_price_delta"),
        sa.ForeignKeyConstraint(["group_id"], ["cafe_option_groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("group_id", "name", name="uq_cafe_option_group_name"),
    )
    with op.batch_alter_table("cafe_options", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_cafe_options_group_id"), ["group_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_cafe_options_organization_id"), ["organization_id"], unique=False)

    op.create_table(
        "cafe_item_option_groups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("item_id", sa.Uuid(), nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.Column("sort", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["group_id"], ["cafe_option_groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["item_id"], ["cafe_menu_items.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("item_id", "group_id", name="uq_cafe_item_option_group"),
    )
    with op.batch_alter_table("cafe_item_option_groups", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_cafe_item_option_groups_item_id"), ["item_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_cafe_item_option_groups_organization_id"), ["organization_id"], unique=False)

    with op.batch_alter_table("cafe_order_lines", schema=None) as batch_op:
        batch_op.add_column(sa.Column("options", sa.JSON(), nullable=False, server_default="[]"))
        batch_op.add_column(sa.Column("note", sa.String(length=120), nullable=False, server_default=""))

    with op.batch_alter_table("cafe_orders", schema=None) as batch_op:
        batch_op.add_column(sa.Column("allergy", sa.String(length=200), nullable=False, server_default=""))

    # ### end Alembic commands ###


def downgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    with op.batch_alter_table("cafe_orders", schema=None) as batch_op:
        batch_op.drop_column("allergy")

    with op.batch_alter_table("cafe_order_lines", schema=None) as batch_op:
        batch_op.drop_column("note")
        batch_op.drop_column("options")

    with op.batch_alter_table("cafe_item_option_groups", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_cafe_item_option_groups_organization_id"))
        batch_op.drop_index(batch_op.f("ix_cafe_item_option_groups_item_id"))

    op.drop_table("cafe_item_option_groups")
    with op.batch_alter_table("cafe_options", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_cafe_options_organization_id"))
        batch_op.drop_index(batch_op.f("ix_cafe_options_group_id"))

    op.drop_table("cafe_options")
    with op.batch_alter_table("cafe_carts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_cafe_carts_organization_id"))

    op.drop_table("cafe_carts")
    op.drop_table("cafe_shop_settings")
    with op.batch_alter_table("cafe_option_groups", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_cafe_option_groups_organization_id"))

    op.drop_table("cafe_option_groups")
    # ### end Alembic commands ###
