"""Sign-ins to the dashboard, one row per identity-provider session, kept for the account's own history.

A row is written once per sign-in (services/account_sign_ins.py) and read back by the account it
belongs to and, as the latest time only, by an Administrator. Retention is ACCOUNT_SIGN_IN_RETENTION_DAYS.
"""

from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, Column, DateTime, Index, String, func, text

from app.core.database import Base

SIGN_IN_METHODS = ("identity_provider", "certificate")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AccountSignIn(Base):
    __tablename__ = "account_sign_ins"

    # uuid5 of (issuer, subject, session): a sign-in reported twice is one row.
    id = Column(String(36), primary_key=True)
    issuer = Column(String(512), nullable=False)
    subject = Column(String(255), nullable=False)
    email = Column(String(320), nullable=False)
    method = Column(String(32), nullable=False, server_default="identity_provider")
    signed_in_at = Column(DateTime(timezone=True), nullable=False)
    recorded_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    # Only an address a trusted proxy named; the frontend's own address says nothing about the person.
    client_ip = Column(String(45), nullable=True)
    ip_source = Column(String(32), nullable=True)
    user_agent = Column(String(256), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "method IN ('identity_provider', 'certificate')", name="ck_account_sign_ins_method"
        ),
        Index("ix_account_sign_ins_subject_ts", "issuer", "subject", text("signed_in_at DESC")),
        Index("ix_account_sign_ins_email_ts", func.lower(email), text("signed_in_at DESC")),
        Index("ix_account_sign_ins_ts", "signed_in_at"),
    )
