"""Join CMP's 048_identity_bindings to the Mini chain.

048 hangs off 047_org_cluster_granted_by like m001 does, so the graph has two heads until this
merge. Mini signs in with client certificates and never consults the bindings table; the table is
created so the schema stays one with CMP's.
"""

revision = "m003_mini_merge_048"
down_revision = ("m002_operator_identity", "048_identity_bindings")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
