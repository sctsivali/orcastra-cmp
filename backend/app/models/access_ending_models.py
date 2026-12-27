"""People who lost a cluster, until the keys and certificates they made for it have ended (services/ended_access.py)."""

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Text, false

from app.core.database import Base

# waiting: something may still work. kept: a connection key stays until its secret is replaced.
WAITING, KEPT, DONE = "waiting", "kept", "done"
# In place of a cluster. With an organization: what the person had there besides clusters, the add-ons.
# Without one: every cluster they made something for, looked up when the row is worked on.
EVERYTHING = "*"


class AccessEnding(Base):
    """One person, one organization they lost their place in, and one cluster it holds.

    The row is written with the removal itself, so a restart or an unreachable cluster loses nothing.
    """

    __tablename__ = "access_endings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    cluster_id = Column(String(255), nullable=False)
    # Lower case: a key or certificate names its owner in whatever case they signed in with.
    user_email = Column(String(255), nullable=False)
    # Who may read about it: the partners of this organization, or only Administrators when it is NULL.
    # The work goes on when the organization is deleted meanwhile.
    organization_id = Column(Integer, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True)
    # When they joined that organization, which spares some of what they had before
    # (ended_access._older_than_the_place). NULL once their role is taken: then everything ends. It also
    # tells a taken role from an organization that was deleted after the removal.
    member_since = Column(DateTime(timezone=True), nullable=True)
    # Whether a purchase alone had given the organization this cluster, as it was at the removal: the
    # buyer can give the cluster up a minute later.
    only_bought = Column(Boolean, nullable=False, server_default=false(), default=False)
    requested_by = Column(String(255), nullable=False)
    requested_at = Column(DateTime(timezone=True), nullable=False)
    state = Column(String(12), nullable=False, server_default=WAITING, default=WAITING)
    # Why something is still left, as a code. NULL while nothing has gone wrong.
    reason = Column(String(32), nullable=True)
    # The names of the keys that stay, as JSON: `here` for the ones that connect this organization, and
    # `elsewhere` for another one's, which only Administrators may read. Never an id or a secret.
    kept_keys = Column(Text, nullable=True)
    attempts = Column(Integer, nullable=False, server_default="0", default=0)
    last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    next_attempt_at = Column(DateTime(timezone=True), nullable=True)
    settled_at = Column(DateTime(timezone=True), nullable=True)
    locked_by = Column(String(96), nullable=True)
    lease_until = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("uq_access_ending", "cluster_id", "user_email", "organization_id", unique=True),
        Index("ix_access_endings_due", "state", "next_attempt_at"),
        Index("ix_access_endings_organization", "organization_id"),
        Index("ix_access_endings_person", "user_email"),
        CheckConstraint("state IN ('waiting', 'kept', 'done')", name="ck_access_endings_state"),
    )
