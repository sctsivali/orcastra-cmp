"""Remember who was removed here until OrcaHub has removed them too.

OrcaHub sends its member list again every few minutes. A removal it did not receive was undone by the
next list. It is now stored with the removal and sent until OrcaHub answers.

Revision ID: 056_member_removals
Revises: 055_access_request_asked_as
"""

from alembic import op
import sqlalchemy as sa

revision = "056_member_removals"
down_revision = "055_access_request_asked_as"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "member_removals",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("user_email", sa.String(length=255), nullable=False),
        sa.Column("requested_by", sa.String(length=255), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(length=12), nullable=False, server_default="waiting"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("refusals", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_by", sa.String(length=96), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("state IN ('waiting', 'taken', 'refused')", name="ck_member_removals_state"),
    )
    op.create_index(
        "uq_member_removal", "member_removals", ["organization_id", sa.text("lower(user_email)")], unique=True
    )
    op.create_index("ix_member_removals_due", "member_removals", ["state", "next_attempt_at"])


def downgrade() -> None:
    # A removal OrcaHub has not taken yet is forgotten, so its next member list brings the person back.
    op.drop_table("member_removals")
