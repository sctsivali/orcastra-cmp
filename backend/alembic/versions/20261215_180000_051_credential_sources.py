"""The allow-list of files an integration key may read app credentials from.

`instance.credentials` keys name a source by id; the path, the format and the keys returned live
here, set by an administrator. Nothing is backfilled: no source exists until one is added, so the
capability reads nothing on a fresh upgrade.

Revision ID: 051_credential_sources
Revises: 050_session_audit_key_name
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "051_credential_sources"
down_revision = "050_session_audit_key_name"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "credential_sources",
        sa.Column("id", sa.String(length=63), primary_key=True),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("path", sa.String(length=1024), nullable=False),
        sa.Column("format", sa.String(length=8), nullable=False),
        sa.Column("keys", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by", sa.String(length=255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("format IN ('env', 'json', 'ini')", name="ck_credential_sources_format"),
    )


def downgrade() -> None:
    # The sources are gone with the table; keys holding `instance.credentials` then read nothing.
    op.drop_table("credential_sources")
