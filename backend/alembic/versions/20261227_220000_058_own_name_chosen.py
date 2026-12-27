"""Remember that a registrant kept a cluster under their own name on purpose.

An own-name row also stands for somebody who had no organization yet, and those follow their owner into
the one they connect. A kept cluster went along. Rows made before this revision say nothing about a
choice, so they behave as they did.

Revision ID: 058_own_name_chosen
Revises: 057_access_endings
"""

from alembic import op
import sqlalchemy as sa

revision = "058_own_name_chosen"
down_revision = "057_access_endings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "organization_clusters",
        sa.Column("own_name_chosen", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    # The clusters stay where they are. The code before this revision can move a kept one again.
    op.drop_column("organization_clusters", "own_name_chosen")
