"""User phone/avatar id, property status, agent applications

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-21
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("phone", sa.String(40), nullable=True))
    op.add_column("users", sa.Column("avatar_public_id", sa.String(255), nullable=True))

    op.add_column(
        "properties",
        sa.Column("status", sa.String(20), nullable=False, server_default="ACTIVE"),
    )
    op.create_index("ix_properties_status", "properties", ["status"])

    op.create_table(
        "agent_applications",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(40), nullable=False),
        sa.Column("experience", sa.String(60), nullable=True),
        sa.Column("primary_market", sa.String(120), nullable=True),
        sa.Column("license_number", sa.String(80), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="PENDING"),
        sa.Column("reviewed_by", sa.String(40), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["reviewed_by"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_agent_applications_email", "agent_applications", ["email"])
    op.create_index("ix_agent_applications_status", "agent_applications", ["status"])


def downgrade() -> None:
    op.drop_index("ix_agent_applications_status", table_name="agent_applications")
    op.drop_index("ix_agent_applications_email", table_name="agent_applications")
    op.drop_table("agent_applications")
    op.drop_index("ix_properties_status", table_name="properties")
    op.drop_column("properties", "status")
    op.drop_column("users", "avatar_public_id")
    op.drop_column("users", "phone")
