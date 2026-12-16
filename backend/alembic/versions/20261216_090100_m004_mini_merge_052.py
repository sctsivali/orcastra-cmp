"""Join CMP's 049-052 (console link sessions, credential sources, session end reasons) to Mini.

049 hangs off 048_identity_bindings like m003 does, so the graph has two heads until this merge.
The CMP revisions carry every schema change; Mini adds none of its own here.
"""

revision = "m004_mini_merge_052"
down_revision = ("m003_mini_merge_048", "052_session_audit_end_reason")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
