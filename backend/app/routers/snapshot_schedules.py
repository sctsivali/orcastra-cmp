"""Operator snapshot schedules.

`require_partner()` sits on the router rather than on each handler: keeping tenants out is the
whole gate, and a per-handler dependency is one a later route can forget to carry.

`_assert_snapshot_surface_enabled` and `_enforce_snapshot_access` from the per-instance snapshot
router are not called here. Both only decide a tenant's ACL, and no tenant reaches this router.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthenticatedUser
from app.core.database import get_db
from app.core.dependencies import check_read_only_mode, require_partner
from app.core.lxd_errors import cluster_call_error
from app.core.lxd_names import LXD_NAME_DESCRIPTION, LXD_NAME_PATTERN
from app.core.org_scope import (
    get_current_allowed_clusters,
    org_scope_dependency,
    project_is_visible,
    verify_cluster_access,
    verify_project_access,
)
from app.core.rbac import is_admin
from app.models.snapshot_schedule_schemas import (
    SnapshotScheduleActionResponse,
    SnapshotScheduleCreateRequest,
    SnapshotScheduleListResponse,
    SnapshotScheduleUpdateRequest,
)
from app.services.activity_logger import get_activity_logger
from app.services.lxd.availability import require_client
from app.services.lxd.lazy_client import client_for
from app.services.lxd.lxd_service import LXDService, get_lxd_service
from app.services.snapshots import schedule_authority, schedule_service as svc
from app.services.snapshots.schedule_runner import RunOutcome, _run_one_guarded
from app.services.migration_fence import (
    MigrationFenceConflict,
    guard_instance_mutation,
)

logger = logging.getLogger(__name__)
activity_logger = get_activity_logger()

router = APIRouter(
    prefix="/snapshot-schedules",
    tags=["Snapshots - Schedules"],
    dependencies=[Depends(require_partner()), Depends(org_scope_dependency)],
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _audit(action: str, schedule: Any, result: str = "success", **details: Any) -> None:
    try:
        activity_logger.log_activity(
            action=action,
            target_type="instance",
            target_id=schedule.instance_name,
            target_host=schedule.cluster_id,
            target_project=schedule.project,
            result=result,
            details={"schedule_id": schedule.id, "schedule_label": schedule.label, **details},
        )
    except Exception:  # pragma: no cover
        logger.warning("Could not write the audit record for %s", action, exc_info=True)


@asynccontextmanager
async def _guard_schedule_mutation(
    *,
    cluster_id: str,
    project: str,
    instance_name: str,
) -> AsyncIterator[None]:
    """Keep the cluster admission lock across schedule service commits."""
    try:
        async with guard_instance_mutation(
            cluster_id=cluster_id,
            project=project,
            instance_name=instance_name,
        ):
            yield
    except MigrationFenceConflict as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc




def _verify_project_for_withdrawal(cluster_id: str, project: Optional[str]) -> str:
    """verify_project_access for pause and delete, without the view-only `default` refusal.

    Both change only the dashboard's own row, never LXD, so an owner whose schedule the
    view-only rule stopped can still stop or remove it. Update, resume and run-now keep
    verify_project_access.
    """
    project = (project or "default").strip() or "default"
    verify_cluster_access(cluster_id)
    if not project_is_visible(cluster_id, project):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to this project")
    return project

@router.get("", response_model=SnapshotScheduleListResponse)
async def list_schedules(
    host: Optional[str] = Query(None, pattern=LXD_NAME_PATTERN, description=LXD_NAME_DESCRIPTION),
    project: Optional[str] = Query(None, pattern=LXD_NAME_PATTERN),
    instance: Optional[str] = Query(None, pattern=LXD_NAME_PATTERN),
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Every schedule on a cluster the caller's organization holds. All three filters are optional.

    A named cluster outside the caller's org scope is refused, as on the fleet snapshot route,
    rather than answered with an empty list that would read as "nothing is scheduled there".
    """
    if host is not None:
        verify_cluster_access(host)
        if project is not None:
            project = verify_project_access(host, project)
    rows = await svc.list_for_actor(
        db, user.email, administrator=is_admin(user), host=host, project=project, instance=instance
    )
    clusters = get_current_allowed_clusters()

    def in_reach(row: Any, removal_only: bool) -> bool:
        # A project that is gone is in nobody's bound, so only the cluster is left to check.
        if removal_only:
            return clusters is None or row.cluster_id in clusters
        return project_is_visible(row.cluster_id, row.project)

    items = [
        svc.to_info(row, removal_only=removal_only) for row, removal_only in rows if in_reach(row, removal_only)
    ]
    return SnapshotScheduleListResponse(total=len(items), items=items)


@router.post("", response_model=SnapshotScheduleActionResponse, status_code=201)
async def create_schedule(
    body: SnapshotScheduleCreateRequest,
    _: None = Depends(check_read_only_mode),
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
    lxd_service: LXDService = Depends(get_lxd_service),
):
    """Create a schedule, refusing anything the cluster's own state contradicts.

    The cluster and normalized project gates run before any database or LXD read, so a Partner on
    a shared cluster cannot use an instance name to probe another organization's project.
    """
    body.project = verify_project_access(body.host, body.project)
    organization_id = await svc.assert_actor_can_schedule_target(
        db,
        user=user,
        host=body.host,
        project=body.project,
    )
    async with _guard_schedule_mutation(
        cluster_id=body.host,
        project=body.project,
        instance_name=body.instance_name,
    ):
        client = await _client(lxd_service, body.host)
        from app.services.lxd import snapshots as snapshots_service
        from app.services.snapshots.schedule_runner import _blocking

        try:
            config, policy = await _blocking(
                snapshots_service.read_instance_config_and_policy,
                client,
                body.instance_name,
                body.project,
                label=f"read {body.instance_name}",
            )
            conflict = svc.upstream_conflict(body.host, body.project, body.instance_name, policy)
            if conflict is not None:
                raise conflict
            rows = await _blocking(
                snapshots_service.list_instance_snapshots,
                client,
                body.instance_name,
                body.project,
                label=f"list {body.instance_name}",
            )
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - mapped as the instance snapshot routes map it
            raise _instance_read_error(exc, body.host, body.instance_name) from exc

        no_room = svc.capacity_conflict(body.instance_name, rows, body.keep_last)
        if no_room is not None:
            raise no_room

        from app.services.break_glass_service import cluster_fingerprint

        schedule = await svc.insert_schedule(
            db,
            body=body,
            owner_email=user.email,
            organization_id=organization_id,
            instance_uuid=config.get("volatile.uuid"),
            cluster_fingerprint=await cluster_fingerprint(body.host),
            now=_now(),
        )
    _audit("instance.snapshot.schedule.create", schedule, summary=svc.to_info(schedule).summary)
    return SnapshotScheduleActionResponse(
        success=True,
        message=f"Snapshots of {body.instance_name} scheduled {svc.to_info(schedule).summary}.",
        schedule=svc.to_info(schedule),
    )


def _instance_read_error(exc: Exception, host: str, name: str) -> HTTPException:
    """404 for an instance the cluster does not have, 503 or 504 for a cluster that did not answer."""
    return cluster_call_error(logger, exc, host=host, action="reading the instance", noun="Instance", name=name)


async def _client(lxd_service: LXDService, host: str):
    return require_client(await client_for(lxd_service, host, label="snapshot-schedules"), host)


@router.patch("/{schedule_id}", response_model=SnapshotScheduleActionResponse)
async def update_schedule(
    body: SnapshotScheduleUpdateRequest,
    schedule_id: int = Path(..., ge=1),
    _: None = Depends(check_read_only_mode),
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
    lxd_service: LXDService = Depends(get_lxd_service),
):
    schedule = await svc.get_owned(db, schedule_id, user.email)
    schedule.project = verify_project_access(schedule.cluster_id, schedule.project)
    async with _guard_schedule_mutation(
        cluster_id=schedule.cluster_id,
        project=schedule.project,
        instance_name=schedule.instance_name,
    ):
        # Re-read the policy: an instance can acquire an upstream schedule between the create and
        # edit, and an edit that ignored that would quietly re-arm a schedule the runner must refuse.
        client = await _client(lxd_service, schedule.cluster_id)
        from app.services.lxd import snapshots as snapshots_service
        from app.services.snapshots.schedule_runner import _blocking

        try:
            _config, policy = await _blocking(
                snapshots_service.read_instance_config_and_policy,
                client,
                schedule.instance_name,
                schedule.project,
                label=f"read {schedule.instance_name}",
            )
        except Exception as exc:  # noqa: BLE001 - mapped by cause
            raise _instance_read_error(exc, schedule.cluster_id, schedule.instance_name) from exc
        conflict = svc.upstream_conflict(
            schedule.cluster_id, schedule.project, schedule.instance_name, policy
        )
        if conflict is not None:
            raise conflict

        svc.apply_update(schedule, body, _now())
        await db.commit()
        await db.refresh(schedule)
    _audit("instance.snapshot.schedule.update", schedule)
    return SnapshotScheduleActionResponse(
        success=True, message="Schedule updated.", schedule=svc.to_info(schedule)
    )


@router.post("/{schedule_id}/pause", response_model=SnapshotScheduleActionResponse)
async def pause_schedule(
    schedule_id: int = Path(..., ge=1),
    _: None = Depends(check_read_only_mode),
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Pause a schedule. Idempotent: pausing a paused schedule succeeds."""
    schedule = await svc.get_owned(db, schedule_id, user.email)
    schedule.project = _verify_project_for_withdrawal(schedule.cluster_id, schedule.project)
    async with _guard_schedule_mutation(
        cluster_id=schedule.cluster_id,
        project=schedule.project,
        instance_name=schedule.instance_name,
    ):
        schedule.state = "paused"
        schedule.paused_reason = f"Paused by {user.email}."
        schedule.due_slot = None
        schedule.updated_at = _now()
        await db.commit()
        await db.refresh(schedule)
    _audit("instance.snapshot.schedule.paused", schedule, by="operator")
    return SnapshotScheduleActionResponse(
        success=True, message="Schedule paused.", schedule=svc.to_info(schedule)
    )


@router.post("/{schedule_id}/resume", response_model=SnapshotScheduleActionResponse)
async def resume_schedule(
    schedule_id: int = Path(..., ge=1),
    _: None = Depends(check_read_only_mode),
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
    lxd_service: LXDService = Depends(get_lxd_service),
):
    """Resume a schedule after re-running the checks that pause one.

    The owner's standing authority, the owner's view-only `default` rule and any upstream LXD
    schedule on the instance are checked again before the schedule is re-armed.
    """
    schedule = await svc.get_owned(db, schedule_id, user.email)
    schedule.project = verify_project_access(schedule.cluster_id, schedule.project)
    async with _guard_schedule_mutation(
        cluster_id=schedule.cluster_id,
        project=schedule.project,
        instance_name=schedule.instance_name,
    ):
        # The caller's current affiliation authorizes management of the row. The original owner's
        # persisted affiliation authorizes its unattended writes. Resume needs both: otherwise a
        # colleague could re-arm a schedule whose durable actor has left, only for the next tick to
        # pause it again.
        refusal = await schedule_authority.standing_authority_refusal(
            db,
            actor_email=schedule.owner_email,
            organization_id=schedule.organization_id,
            cluster_id=schedule.cluster_id,
            project=schedule.project,
        )
        if refusal is None:
            # A purchase past its paid term: resuming would only pause it again at the next tick.
            refusal = await schedule_authority.paid_term_refusal(db, schedule)
        if refusal is None:
            # The owner's own view-only `default` rule, so an Admin resuming a partner's schedule
            # there is told now rather than watching it pause again at the next tick.
            refusal = await schedule_authority.default_view_only_refusal(db, schedule)
        if refusal is not None and refusal.code == schedule_authority.OWNER_ROLE_UNREADABLE:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error": "identity_provider_unavailable", "message": refusal.message},
                headers={"Retry-After": "30"},
            )
        if refusal is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"error": refusal.code, "message": refusal.message},
            )

        client = await _client(lxd_service, schedule.cluster_id)
        from app.services.lxd import snapshots as snapshots_service
        from app.services.snapshots import recurrence
        from app.services.snapshots.schedule_runner import _blocking

        try:
            _config, policy = await _blocking(
                snapshots_service.read_instance_config_and_policy,
                client,
                schedule.instance_name,
                schedule.project,
                label=f"read {schedule.instance_name}",
            )
        except Exception as exc:  # noqa: BLE001 - mapped by cause
            raise _instance_read_error(exc, schedule.cluster_id, schedule.instance_name) from exc
        conflict = svc.upstream_conflict(
            schedule.cluster_id, schedule.project, schedule.instance_name, policy
        )
        if conflict is not None:
            raise conflict

        now = _now()
        schedule.state = "active"
        schedule.paused_reason = None
        schedule.consecutive_failures = 0
        schedule.last_error = None
        schedule.due_slot = None
        schedule.next_run_at = recurrence.next_slot_after(
            schedule.frequency, schedule.hour_utc, schedule.minute_utc, schedule.weekday, now
        )
        schedule.updated_at = now
        await db.commit()
        await db.refresh(schedule)
    _audit("instance.snapshot.schedule.update", schedule, resumed=True)
    return SnapshotScheduleActionResponse(
        success=True, message="Schedule resumed.", schedule=svc.to_info(schedule)
    )


@router.delete("/{schedule_id}", response_model=SnapshotScheduleActionResponse)
async def delete_schedule(
    schedule_id: int = Path(..., ge=1),
    _: None = Depends(check_read_only_mode),
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Remove the schedule. The snapshots it already took stay and expire on their own.

    A schedule that can never run again, because its project or organization is gone, can still be
    removed by its organization or by an Administrator.

    There is no `keep_snapshots=false`: to remove the snapshots, delete them from the list, where
    the per-snapshot ownership gate checks each one.
    """
    schedule, removal_only = await svc.get_removable(
        db, schedule_id, user.email, administrator=is_admin(user)
    )
    if removal_only:
        verify_cluster_access(schedule.cluster_id)
    else:
        schedule.project = _verify_project_for_withdrawal(schedule.cluster_id, schedule.project)
    async with _guard_schedule_mutation(
        cluster_id=schedule.cluster_id,
        project=schedule.project,
        instance_name=schedule.instance_name,
    ):
        _audit(
            "instance.snapshot.schedule.delete", schedule, **({"removal_only": True} if removal_only else {})
        )
        await db.delete(schedule)
        await db.commit()
    return SnapshotScheduleActionResponse(
        success=True,
        message="Schedule removed. The snapshots it took stay where they are.",
    )


@router.post("/{schedule_id}/run-now", response_model=SnapshotScheduleActionResponse)
async def run_schedule_now(
    schedule_id: int = Path(..., ge=1),
    _: None = Depends(check_read_only_mode),
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
    lxd_service: LXDService = Depends(get_lxd_service),
):
    """Run this schedule now, through the scheduler's own code path.

    Useful before a risky change, or to prove a schedule works without waiting for its slot.
    `due_slot` is set to now, so the snapshot is named for this moment rather than for a slot that
    has not come round.
    """
    schedule = await svc.get_owned(db, schedule_id, user.email)
    schedule.project = verify_project_access(schedule.cluster_id, schedule.project)
    if schedule.state != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "schedule_is_paused",
                "message": "Resume this schedule before running it.",
            },
        )

    async with _guard_schedule_mutation(
        cluster_id=schedule.cluster_id,
        project=schedule.project,
        instance_name=schedule.instance_name,
    ):
        now = _now()
        schedule.due_slot = now
        await db.commit()
        outcome: RunOutcome = await _run_one_guarded(
            db,
            schedule,
            now=now,
            lxd_service=lxd_service,
        )

        from app.services.snapshots.schedule_scheduler import settle_row

        settle_row(schedule, outcome, now)
        await db.commit()
        await db.refresh(schedule)

    if outcome.result in ("success", "replayed"):
        return SnapshotScheduleActionResponse(
            success=True,
            message=f"Snapshot {outcome.snapshot} taken.",
            schedule=svc.to_info(schedule),
        )
    detail = outcome.refusal.message if outcome.refusal else (outcome.error or "The run failed.")
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "error": outcome.refusal.code if outcome.refusal else "schedule_run_failed",
            "message": detail,
        },
    )
