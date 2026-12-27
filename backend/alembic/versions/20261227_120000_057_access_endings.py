"""Remember who lost a cluster until the keys and certificates they made for it have ended.

An API key and a cluster certificate kept working after the person who made them was removed. Both are
now ended with the removal. The row keeps that going while a cluster or the key store does not answer.

Revision ID: 057_access_endings
Revises: 056_member_removals
"""

from alembic import op
import sqlalchemy as sa

revision = "057_access_endings"
down_revision = "056_member_removals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "access_endings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("cluster_id", sa.String(length=255), nullable=False),
        sa.Column("user_email", sa.String(length=255), nullable=False),
        sa.Column(
            "organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("member_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("only_bought", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("requested_by", sa.String(length=255), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(length=12), nullable=False, server_default="waiting"),
        sa.Column("reason", sa.String(length=32), nullable=True),
        sa.Column("kept_keys", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_by", sa.String(length=96), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("state IN ('waiting', 'kept', 'done')", name="ck_access_endings_state"),
    )
    op.create_index("uq_access_ending", "access_endings", ["cluster_id", "user_email", "organization_id"], unique=True)
    op.create_index("ix_access_endings_due", "access_endings", ["state", "next_attempt_at"])
    op.create_index("ix_access_endings_organization", "access_endings", ["organization_id"])
    op.create_index("ix_access_endings_person", "access_endings", ["user_email"])


def downgrade() -> None:
    # A key or certificate that has not ended yet keeps working until somebody revokes it.
    op.drop_table("access_endings")
