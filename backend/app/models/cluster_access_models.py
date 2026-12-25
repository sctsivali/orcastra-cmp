"""Requests to join a cluster someone else registered, and the view-only grants they can end in.

A request ends in one of two levels. `full` makes the requester a partner of the organization that
registered the cluster; when OrcaHub owns that roster, the approval is sent there and the request
waits for the member row. `view` is a grant on this one cluster, kept here and read by
core/view_only.py. The request row is the durable record of the delivery, so a restart or an OrcaHub
outage loses nothing (services/cluster_access/sweeper.py).

important: a cluster id is free text and can be registered again by someone else, so both tables carry
the registration they were made for (models/cluster_registration_models.py). An id with a newer
registration makes an old request unanswerable and an old grant reach nothing.
"""

from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, func, text

from app.core.database import Base

REQUEST_STATES = ("pending", "delivering", "waiting", "failed", "approved", "declined", "expired")
OPEN_STATES = ("pending", "delivering", "waiting", "failed")
VIEW, FULL = "view", "full"


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ClusterAccessRequest(Base):
    __tablename__ = "cluster_access_requests"

    id = Column(String(36), primary_key=True)
    cluster_id = Column(String(255), nullable=False)
    registration_id = Column(String(64), nullable=False)
    # The id the requester typed for a server registered under `cluster_id`. They read this one until
    # they reach the cluster. Empty when they typed the cluster's own id.
    asked_as = Column(String(255), nullable=True)
    # As the requester's token spells it: member rows are matched on the exact address.
    requester_email = Column(String(255), nullable=False)
    # The account that asked. An address bound to another account since then is not that person.
    requester_issuer = Column(String(512), nullable=True)
    requester_subject = Column(String(255), nullable=True)
    match_code = Column(String(8), nullable=False)
    state = Column(String(12), nullable=False, server_default="pending", default="pending")
    level = Column(String(8), nullable=True, comment="view | full, once answered")
    organization_id = Column(Integer, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True)
    decided_by = Column(String(255), nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)

    # Delivery to OrcaHub. `round` is part of the event id: the same round is the same event.
    round = Column(Integer, nullable=False, server_default="1", default=1)
    attempts = Column(Integer, nullable=False, server_default="0", default=0)
    next_attempt_at = Column(DateTime(timezone=True), nullable=True)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    outcome = Column(String(16), nullable=True, comment="added | already_member | invited | refused")
    reason = Column(String(48), nullable=True)
    roster_push = Column(String(12), nullable=True, comment="scheduled | delayed | off")
    invitation_expires_at = Column(DateTime(timezone=True), nullable=True)
    locked_by = Column(String(96), nullable=True)
    lease_until = Column(DateTime(timezone=True), nullable=True)

    expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)

    __table_args__ = (
        # important: this index, not the read before the insert, keeps one open request per person
        # and cluster when two are sent at once.
        Index(
            "uq_cluster_access_request_open",
            "cluster_id",
            func.lower(requester_email),
            unique=True,
            postgresql_where=text("state IN ('pending', 'delivering', 'waiting', 'failed')"),
        ),
        Index("ix_cluster_access_requests_email", func.lower(requester_email), "created_at"),
        Index("ix_cluster_access_requests_due", "state", "next_attempt_at"),
        CheckConstraint(
            "state IN ('pending', 'delivering', 'waiting', 'failed', 'approved', 'declined', 'expired')",
            name="ck_cluster_access_requests_state",
        ),
        CheckConstraint("level IS NULL OR level IN ('view', 'full')", name="ck_cluster_access_requests_level"),
    )


class ClusterViewer(Base):
    """One person who may look at one cluster and change nothing on it."""

    __tablename__ = "cluster_viewers"

    id = Column(Integer, primary_key=True, autoincrement=True)
    cluster_id = Column(String(255), nullable=False)
    registration_id = Column(String(64), nullable=False)
    user_email = Column(String(255), nullable=False)
    # Whose cluster they look at: the organization that registered it, or the registrant when the
    # cluster has no organization. The grant ends when that binding does.
    organization_id = Column(Integer, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True)
    registrant = Column(String(255), nullable=True)
    granted_by = Column(String(255), nullable=False)
    request_id = Column(String(36), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

    __table_args__ = (
        Index("uq_cluster_viewer", "cluster_id", func.lower(user_email), unique=True),
        # Read on every request a partner makes.
        Index("ix_cluster_viewers_email", func.lower(user_email)),
        CheckConstraint(
            "organization_id IS NOT NULL OR registrant IS NOT NULL", name="ck_cluster_viewers_holder"
        ),
    )
