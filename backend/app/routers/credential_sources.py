"""Settings > Integrations > App Credentials: the allow-list behind `instance.credentials`.

Administrator only. Each source names one guest file, its format and the keys an integration key
may read from it (services/instance_credentials/sources.py). Test reads a source on one instance
and reports which keys it found, never their values: an Administrator can already open a terminal
on any instance, so this adds no reach, only a way to check a path before integrations rely on it.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import AuthenticatedUser, check_read_only_mode, require_admin
from app.core.lxd_names import LXD_NAME_PATTERN
from app.models.credential_source_models import CredentialSource
from app.services.activity_logger import get_activity_logger
from app.services.instance_credentials import budget, reading, sources

router = APIRouter(
    prefix="/credential-sources",
    tags=["Credential Sources"],
    dependencies=[Depends(require_admin())],
)

Format = Literal["env", "json", "ini"]


class CredentialSourceFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(..., max_length=200)
    description: Optional[str] = Field(None, max_length=1000)
    path: str = Field(..., max_length=2048)
    format: Format
    keys: List[str] = Field(..., max_length=100)
    enabled: bool = True


class CredentialSourceCreate(CredentialSourceFields):
    id: str = Field(..., max_length=100)


class CredentialSourceView(BaseModel):
    id: str
    label: str
    description: Optional[str] = None
    path: str
    format: Format
    keys: List[str]
    enabled: bool
    created_by: Optional[str] = None
    created_at: Optional[str] = None
    updated_by: Optional[str] = None
    updated_at: Optional[str] = None


class CredentialSourceListView(BaseModel):
    sources: List[CredentialSourceView]
    limit: int = sources.MAX_SOURCES


class CredentialSourceTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cluster_id: str = Field(..., min_length=1, max_length=253)
    project: str = Field("default", pattern=LXD_NAME_PATTERN)
    instance: str = Field(..., pattern=LXD_NAME_PATTERN)


class CredentialSourceTestResult(BaseModel):
    ready: bool
    state: Literal["ready", "not_ready", "unreadable"] = Field(
        ..., description="not_ready clears once the app writes its file; unreadable needs the source or the guest fixed",
    )
    reason: Optional[str] = Field(None, description="Why it is not ready, or why the file cannot be read")
    message: str
    found_keys: List[str]
    missing_keys: List[str]


def _view(row: CredentialSource) -> CredentialSourceView:
    return CredentialSourceView(
        id=row.id, label=row.label, description=row.description, path=row.path, format=row.format,
        keys=list(row.keys or []), enabled=bool(row.enabled), created_by=row.created_by,
        created_at=sources.stamp(row.created_at), updated_by=row.updated_by, updated_at=sources.stamp(row.updated_at),
    )


def _invalid(exc: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail={"code": "invalid_source", "message": str(exc)})


def _not_found(source_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"code": "source_not_found", "message": f"No credential source '{source_id}'."})


@router.get("", response_model=CredentialSourceListView)
async def list_credential_sources(response: Response, db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store, private"
    return CredentialSourceListView(sources=[_view(row) for row in await sources.list_sources(db)])


@router.post("", response_model=CredentialSourceView, status_code=status.HTTP_201_CREATED)
async def create_credential_source(
    body: CredentialSourceCreate,
    user: AuthenticatedUser = Depends(require_admin()),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(check_read_only_mode),
):
    try:
        row = await sources.create_source(db, body.id, body.model_dump(exclude={"id"}), user.email or "")
    except sources.SourceInvalid as exc:
        raise _invalid(exc) from None
    except sources.SourceExists:
        raise HTTPException(
            status_code=409, detail={"code": "source_exists", "message": f"A source with id '{body.id}' already exists."},
        ) from None
    except sources.TooManySources:
        raise HTTPException(
            status_code=409,
            detail={"code": "too_many_sources", "message": f"At most {sources.MAX_SOURCES} sources may exist. Delete one first."},
        ) from None
    return _view(row)


@router.put("/{source_id}", response_model=CredentialSourceView)
async def update_credential_source(
    source_id: str,
    body: CredentialSourceFields,
    user: AuthenticatedUser = Depends(require_admin()),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(check_read_only_mode),
):
    try:
        row = await sources.update_source(db, source_id, body.model_dump(), user.email or "")
    except sources.SourceInvalid as exc:
        raise _invalid(exc) from None
    except sources.SourceNotFound:
        raise _not_found(source_id) from None
    return _view(row)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_credential_source(
    source_id: str,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(check_read_only_mode),
):
    try:
        await sources.delete_source(db, source_id)
    except sources.SourceNotFound:
        raise _not_found(source_id) from None


@router.post("/{source_id}/test", response_model=CredentialSourceTestResult)
async def test_credential_source(
    source_id: str,
    body: CredentialSourceTestRequest,
    response: Response,
    user: AuthenticatedUser = Depends(require_admin()),
    db: AsyncSession = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store, private"
    try:
        spec = sources.spec_of(await sources.get_source(db, source_id))
    except sources.SourceNotFound:
        raise _not_found(source_id) from None
    except sources.SourceInvalid as exc:
        raise _invalid(exc) from None
    # The spec is detached; the connection goes back before the guest read.
    await db.close()
    budget.spend_admin_test(user.email or str(user.user_id or "admin"))

    def audit(result: str, **details: object) -> None:
        get_activity_logger().log_activity(
            action="deployment.credential_source.test", target_type="credential_source", target_id=source_id,
            target_host=body.cluster_id, target_project=body.project, result=result,
            details={"instance": body.instance, **details},
        )

    try:
        outcome = await reading.read_source(spec, body.cluster_id, body.project, body.instance)
    except HTTPException as refusal:
        detail = refusal.detail if isinstance(refusal.detail, dict) else {"message": str(refusal.detail)}
        audit("failure", reason=detail.get("reason") or detail.get("code"))
        if refusal.status_code == 422:
            # Not a request error here: the file is what is wrong, and the dialog shows why.
            return CredentialSourceTestResult(
                ready=False, state="unreadable", reason=str(detail.get("reason") or "source_unreadable"),
                message=str(detail.get("message") or ""), found_keys=[], missing_keys=list(spec.keys),
            )
        raise

    audit("success", ready=outcome.ready, reason=outcome.reason, keys=sorted(outcome.fields))
    # Names only. The values are dropped here, before anything leaves this function.
    return CredentialSourceTestResult(
        ready=outcome.ready, state="ready" if outcome.ready else "not_ready", reason=outcome.reason,
        message=outcome.message or "Every key was found.",
        found_keys=[key for key in spec.keys if key in outcome.fields],
        missing_keys=[key for key in spec.keys if key not in outcome.fields],
    )
