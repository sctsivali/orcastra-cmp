"""Join CMP's 053 (account sign-in history) to Mini.

053 hangs off 052_session_audit_end_reason like m004 does, so the graph has two heads until this
merge. The CMP revision carries the table; Mini records its certificate sign-ins in it too.
"""

revision = "m005_mini_merge_053"
down_revision = ("m004_mini_merge_052", "053_account_sign_ins")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
