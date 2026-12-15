"""Keep the integration key's name on a console session it opened.

The session history reads "customer via <key>". With only the key's id stored, that row showed an
opaque id, and nothing at all once the key was deleted. The name is copied at connect time, like a
person's email, so the record stays readable. Nullable, nothing backfilled: a 049 row falls back to
the key's id.

Revision ID: 050_session_audit_key_name
Revises: 049_session_audit_key_subject
"""

from alembic import op
import sqlalchemy as sa

revision = "050_session_audit_key_name"
down_revision = "049_session_audit_key_subject"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("session_audit_logs", sa.Column("api_key_name", sa.String(length=100), nullable=True))


def downgrade() -> None:
    # The rows stay; their history shows the key's id instead of its name.
    op.drop_column("session_audit_logs", "api_key_name")
