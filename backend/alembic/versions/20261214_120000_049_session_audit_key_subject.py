"""Name the integration key and its customer on a console session the key opened.

A console link (POST /integrations/console-tickets) opens a terminal or console with no person
behind it: the actor is the key, and the integration says which of its customers the link was for.
Three nullable columns carry both; a person's session leaves them empty. Nothing is backfilled.

Revision ID: 049_session_audit_key_subject
Revises: 048_identity_bindings
"""

from alembic import op
import sqlalchemy as sa

revision = "049_session_audit_key_subject"
down_revision = "048_identity_bindings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("session_audit_logs", sa.Column("api_key_id", sa.String(length=255), nullable=True))
    op.add_column("session_audit_logs", sa.Column("subject_external_id", sa.String(length=200), nullable=True))
    op.add_column("session_audit_logs", sa.Column("subject_email", sa.String(length=320), nullable=True))
    op.create_index("ix_session_audit_logs_api_key_id", "session_audit_logs", ["api_key_id"])


def downgrade() -> None:
    # The rows stay; only which key and customer opened them is forgotten.
    op.drop_index("ix_session_audit_logs_api_key_id", table_name="session_audit_logs")
    op.drop_column("session_audit_logs", "subject_email")
    op.drop_column("session_audit_logs", "subject_external_id")
    op.drop_column("session_audit_logs", "api_key_id")
