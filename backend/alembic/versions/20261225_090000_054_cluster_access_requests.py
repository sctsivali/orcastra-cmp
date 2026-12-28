"""Let a second person ask for a cluster that is already registered.

Registering such a cluster stays refused. The request is a row the people who run the cluster answer:
`full` makes the requester a partner of their organization, `view` writes a cluster_viewers row that
lets the requester look at that one cluster. Both tables start empty and nothing is backfilled.

Revision ID: 054_cluster_access_requests
Revises: 053_account_sign_ins
"""

from alembic import op
import sqlalchemy as sa

revision = "054_cluster_access_requests"
down_revision = "053_account_sign_ins"
branch_labels = None
depends_on = None

_OPEN = "state IN ('pending', 'delivering', 'waiting', 'failed')"


def _moment(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "cluster_access_requests",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("cluster_id", sa.String(length=255), nullable=False),
        sa.Column("registration_id", sa.String(length=64), nullable=False),
        sa.Column("requester_email", sa.String(length=255), nullable=False),
        sa.Column("requester_issuer", sa.String(length=512), nullable=True),
        sa.Column("requester_subject", sa.String(length=255), nullable=True),
        sa.Column("match_code", sa.String(length=8), nullable=False),
        sa.Column("state", sa.String(length=12), nullable=False, server_default="pending"),
        sa.Column("level", sa.String(length=8), nullable=True, comment="view | full, once answered"),
        sa.Column(
            "organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("decided_by", sa.String(length=255), nullable=True),
        _moment("decided_at"),
        sa.Column("round", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        _moment("next_attempt_at"),
        _moment("delivered_at"),
        sa.Column(
            "outcome", sa.String(length=16), nullable=True, comment="added | already_member | invited | refused"
        ),
        sa.Column("reason", sa.String(length=48), nullable=True),
        sa.Column("roster_push", sa.String(length=12), nullable=True, comment="scheduled | delayed | off"),
        _moment("invitation_expires_at"),
        sa.Column("locked_by", sa.String(length=96), nullable=True),
        _moment("lease_until"),
        _moment("expires_at", nullable=False),
        _moment("created_at", nullable=False),
        _moment("updated_at", nullable=False),
        sa.CheckConstraint(
            "state IN ('pending', 'delivering', 'waiting', 'failed', 'approved', 'declined', 'expired')",
            name="ck_cluster_access_requests_state",
        ),
        sa.CheckConstraint("level IS NULL OR level IN ('view', 'full')", name="ck_cluster_access_requests_level"),
    )
    op.create_index(
        "uq_cluster_access_request_open",
        "cluster_access_requests",
        ["cluster_id", sa.text("lower(requester_email)")],
        unique=True,
        postgresql_where=sa.text(_OPEN),
    )
    op.create_index(
        "ix_cluster_access_requests_email",
        "cluster_access_requests",
        [sa.text("lower(requester_email)"), "created_at"],
    )
    op.create_index("ix_cluster_access_requests_due", "cluster_access_requests", ["state", "next_attempt_at"])

    op.create_table(
        "cluster_viewers",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("cluster_id", sa.String(length=255), nullable=False),
        sa.Column("registration_id", sa.String(length=64), nullable=False),
        sa.Column("user_email", sa.String(length=255), nullable=False),
        sa.Column(
            "organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column("registrant", sa.String(length=255), nullable=True),
        sa.Column("granted_by", sa.String(length=255), nullable=False),
        sa.Column("request_id", sa.String(length=36), nullable=True),
        _moment("created_at", nullable=False),
        sa.CheckConstraint(
            "organization_id IS NOT NULL OR registrant IS NOT NULL", name="ck_cluster_viewers_holder"
        ),
    )
    op.create_index(
        "uq_cluster_viewer", "cluster_viewers", ["cluster_id", sa.text("lower(user_email)")], unique=True
    )
    op.create_index("ix_cluster_viewers_email", "cluster_viewers", [sa.text("lower(user_email)")])


def downgrade() -> None:
    # Open requests are dropped and every view-only grant ends. Partners already added stay members.
    op.drop_table("cluster_viewers")
    op.drop_table("cluster_access_requests")
