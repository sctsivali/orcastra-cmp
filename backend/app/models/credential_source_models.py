"""The allow-list of files an integration key may read app credentials from (`instance.credentials`).

One row per source. An administrator manages them in Settings; a key names a source by id and
never sends a path (services/instance_credentials).
"""

from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, JSON, String
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base

CREDENTIAL_SOURCE_FORMATS = ("env", "json", "ini")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class CredentialSource(Base):
    __tablename__ = "credential_sources"

    # The id an integration sends. Never reused for another file while integrations still call it,
    # so it cannot be renamed: an edit keeps it, a delete frees it.
    id = Column(String(63), primary_key=True)
    label = Column(String(100), nullable=False)
    description = Column(String(500), nullable=True)
    path = Column(String(1024), nullable=False)
    format = Column(String(8), nullable=False)
    keys = Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)

    __table_args__ = (
        CheckConstraint("format IN ('env', 'json', 'ini')", name="ck_credential_sources_format"),
    )
