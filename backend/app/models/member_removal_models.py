"""Members removed here, until OrcaHub has removed them too (services/member_removals.py)."""

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, func

from app.core.database import Base

WAITING, TAKEN, REFUSED = "waiting", "taken", "refused"


class MemberRemoval(Base):
    """One person removed from one organization that OrcaHub manages, and what OrcaHub answered.

    The row is written with the removal itself, so a restart or an OrcaHub outage loses nothing.
    """

    __tablename__ = "member_removals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    organization_id = Column(Integer, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    user_email = Column(String(255), nullable=False)
    requested_by = Column(String(255), nullable=False)
    requested_at = Column(DateTime(timezone=True), nullable=False)
    state = Column(String(12), nullable=False, server_default=WAITING, default=WAITING)
    attempts = Column(Integer, nullable=False, server_default="0", default=0)
    refusals = Column(Integer, nullable=False, server_default="0", default=0)
    last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    next_attempt_at = Column(DateTime(timezone=True), nullable=True)
    # When OrcaHub took it, or was asked for the last time.
    settled_at = Column(DateTime(timezone=True), nullable=True)
    locked_by = Column(String(96), nullable=True)
    lease_until = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("uq_member_removal", "organization_id", func.lower(user_email), unique=True),
        Index("ix_member_removals_due", "state", "next_attempt_at"),
        CheckConstraint("state IN ('waiting', 'taken', 'refused')", name="ck_member_removals_state"),
    )
