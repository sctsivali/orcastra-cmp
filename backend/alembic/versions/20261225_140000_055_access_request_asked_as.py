"""Remember the id someone typed for a server that is registered under another one.

They are told the server is registered, not under which name, so their own request has to be shown
under the id they typed. Empty for every request made by the cluster's own id, the existing ones too.

Revision ID: 055_access_request_asked_as
Revises: 054_cluster_access_requests
"""

from alembic import op
import sqlalchemy as sa

revision = "055_access_request_asked_as"
down_revision = "054_cluster_access_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cluster_access_requests", sa.Column("asked_as", sa.String(length=255), nullable=True))


def downgrade() -> None:
    # important: the code before this revision shows every requester the cluster's real id. Requests
    # that hide it and were never approved are removed; whoever sent one can ask again.
    op.execute(
        "DELETE FROM cluster_access_requests "
        "WHERE asked_as IS NOT NULL AND state IN ('pending', 'declined', 'expired')"
    )
    op.drop_column("cluster_access_requests", "asked_as")
