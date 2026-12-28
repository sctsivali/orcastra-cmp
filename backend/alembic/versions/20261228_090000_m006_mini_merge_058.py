"""Join CMP's 054 to 058 (cluster access requests, member removals, access endings) to Mini.

054 hangs off 053_account_sign_ins like m005 does, so the graph has two heads until this merge. The CMP
revisions carry the tables; Mini answers requests and ends access through them too.
"""

revision = "m006_mini_merge_058"
down_revision = ("m005_mini_merge_053", "058_own_name_chosen")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
