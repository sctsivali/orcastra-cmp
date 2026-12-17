"""Record each sign-in so an account can see its own sign-in history and an Administrator the latest.

One row per identity-provider session (or Mini certificate sign-in). The address is kept only when
a trusted proxy named it. Nothing is backfilled: no sign-in was recorded before this revision, so
every account reads "no earlier sign-in" until its next one.

Revision ID: 053_account_sign_ins
Revises: 052_session_audit_end_reason
"""

from alembic import op
import sqlalchemy as sa

revision = "053_account_sign_ins"
down_revision = "052_session_audit_end_reason"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "account_sign_ins",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("issuer", sa.String(length=512), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("method", sa.String(length=32), nullable=False, server_default="identity_provider"),
        sa.Column("signed_in_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("client_ip", sa.String(length=45), nullable=True),
        sa.Column("ip_source", sa.String(length=32), nullable=True),
        sa.Column("user_agent", sa.String(length=256), nullable=True),
        sa.CheckConstraint(
            "method IN ('identity_provider', 'certificate')", name="ck_account_sign_ins_method"
        ),
    )
    op.create_index(
        "ix_account_sign_ins_subject_ts",
        "account_sign_ins",
        ["issuer", "subject", sa.text("signed_in_at DESC")],
    )
    op.create_index(
        "ix_account_sign_ins_email_ts",
        "account_sign_ins",
        [sa.text("lower(email)"), sa.text("signed_in_at DESC")],
    )
    op.create_index("ix_account_sign_ins_ts", "account_sign_ins", ["signed_in_at"])


def downgrade() -> None:
    # The history goes with the table; Settings then shows no sign-ins until the next upgrade.
    op.drop_index("ix_account_sign_ins_ts", table_name="account_sign_ins")
    op.drop_index("ix_account_sign_ins_email_ts", table_name="account_sign_ins")
    op.drop_index("ix_account_sign_ins_subject_ts", table_name="account_sign_ins")
    op.drop_table("account_sign_ins")
