"""Say why a console or terminal session ended on its disconnect row.

A socket closed because its access was revoked, its key lost its grant or its break-glass grant
expired left the same disconnect row as a customer closing the tab. `end_reason` keeps the close
token the server sent (ex; access_revoked:access_ended) or which side of the relay went away
(client_closed, upstream_closed, upstream_lost). Nullable, nothing backfilled: older rows and
connect rows have none, and code before 052 runs on the new schema unchanged.

Revision ID: 052_session_audit_end_reason
Revises: 051_credential_sources
"""

from alembic import op
import sqlalchemy as sa

revision = "052_session_audit_end_reason"
down_revision = "051_credential_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A close reason token is at most 64 bytes (core/ws_close.py MAX_REASON_BYTES).
    op.add_column("session_audit_logs", sa.Column("end_reason", sa.String(length=64), nullable=True))


def downgrade() -> None:
    # The rows stay; their history no longer says why a session ended.
    op.drop_column("session_audit_logs", "end_reason")
