"""Bind each email address to the identity-provider account it first signed in as.

Organization membership is keyed by email, so an account that could take another's address at the
identity provider would inherit its organizations. One row per (issuer, email) records the subject
first seen; services/identity_binding.py refuses a later token for that email with another subject.
Nothing is backfilled: every address binds at its next sign-in.

Revision ID: 048_identity_bindings
Revises: 047_org_cluster_granted_by
"""

from alembic import op
import sqlalchemy as sa

revision = "048_identity_bindings"
down_revision = "047_org_cluster_granted_by"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "identity_bindings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("issuer", sa.String(length=512), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("issuer", "email", name="uq_identity_binding_issuer_email"),
    )
    op.create_index("ix_identity_bindings_email", "identity_bindings", ["email"])


def downgrade() -> None:
    # Every address signs in unbound again; nothing else reads the table.
    op.drop_index("ix_identity_bindings_email", table_name="identity_bindings")
    op.drop_table("identity_bindings")
