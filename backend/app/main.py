"""Orcastra CMP backend API: the FastAPI application entry point."""

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Dict
from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect
from starlette.responses import Response
import requests

from app.core.api_key_errors import key_first_validation_handler
from app.core.error_sanitizer import (
    GENERIC_SERVER_ERROR, client_error_body, cluster_error_text, public_server_detail, redact_database_values, reference_for, sanitize_error,
)
from app.core.blocking import BlockingPoolFull, BlockingTimeout
from app.core.outage import cause_of, outage_from
from app.core.refusals import KINDS as REFUSAL_KINDS, refusal_behind
from app.core.vault_client import VaultClientError, flush_failed_reads
from app.middleware.body_limit import RequestBodyLimitMiddleware
from app.middleware.byte_units import ByteUnitsMiddleware
from app.middleware.relative_redirect import RelativeRedirectMiddleware
from app.middleware.stream_cut import StreamCutMiddleware
from app.middleware.security import apply_security_headers
import uvicorn
import urllib3

# LXD clusters serve self-signed certificates, so unverified HTTPS requests are expected.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

from app.core import build_identity, vault_probe, vault_status, vault_token
from app.core.config import get_settings
from app.editions import current_edition
from app.core.logging_config import setup_logging
from app.middleware import (
    AccessLogMiddleware,
    InteractiveSocketLimitMiddleware,
    RequestIdMiddleware,
    RequestSecurityMiddleware,
    SecurityHeadersMiddleware,
)
from app.routers import (
    vms_router, 
    images_router, 
    nodes_router, 
    projects_router, 
    tags_router,
    instances_router,
    profiles_router,
    networks_router,
    network_acls_router,
    storage_pools_router,
    storage_volumes_router,
    lxd_operations_router,
    lxd_warnings_router,
    lxd_server_router,
    identities_router,
    groups_router,
    ipam_router,
    my_keys_router,
)
from app.routers.terminal import router as terminal_router
from app.routers.system import router as system_router
from app.routers.host_health import router as host_health_router
from app.routers.cluster_registration import router as cluster_registration_router
from app.services.lxd_cert_manager import LXDCertManagerError
from app.services.lxd_service import (
    get_lxd_service,
    LXDConnectionError,
    LXDLocalStorageError,
)

# Configure structured JSON logging
settings_for_logging = get_settings()
setup_logging(
    service_name="orcastra-backend",
    version=settings_for_logging.app_version or "0.0.0",
    log_level="DEBUG" if settings_for_logging.debug else "INFO",
    json_logs=not settings_for_logging.debug  # JSON in production, human-readable in dev
)
logger = logging.getLogger(__name__)


async def _recover_durable_instance_jobs_once() -> tuple[int, int]:
    """Run both durable instance-job reconcilers under their database leases."""
    from app.services.instance_operation_audit import drain_instance_operation_audits
    from app.services.instance_specifications import recover_instance_operation_jobs

    specification_jobs = 0
    create_jobs = 0
    try:
        await drain_instance_operation_audits()
    except Exception as exc:  # noqa: BLE001 - job reconciliation must still run
        logger.warning(
            "Could not replay durable instance-operation audits: %s",
            sanitize_error(str(exc)),
        )
    try:
        specification_jobs = await recover_instance_operation_jobs()
    except Exception as exc:  # noqa: BLE001 - create recovery must still get its turn
        logger.warning(
            "Could not recover instance specification jobs: %s",
            sanitize_error(str(exc)),
        )
    try:
        create_jobs = await get_lxd_service().recover_create_operation_jobs()
    except Exception as exc:  # noqa: BLE001 - specification recovery already completed
        logger.warning(
            "Could not recover instance create jobs: %s",
            sanitize_error(str(exc)),
        )
    try:
        # A recovered worker may have committed a terminal verdict after the first drain.
        await drain_instance_operation_audits()
    except Exception as exc:  # noqa: BLE001 - the next sweep retains the same event identity
        logger.warning(
            "Could not drain recovered instance-operation audits: %s",
            sanitize_error(str(exc)),
        )
    return specification_jobs, create_jobs


async def _durable_instance_job_recovery_loop() -> None:
    # A process can die immediately after renewing a lease. Startup cannot safely steal that
    # fresh lease from another API worker, so one shared loop revisits both job kinds after lease
    # expiry instead of leaving either kind stranded until another deployment.
    while True:
        await asyncio.sleep(60)
        try:
            await _recover_durable_instance_jobs_once()
        except Exception as exc:  # noqa: BLE001 - a transient DB/cluster fault is retryable
            logger.warning(
                "Could not run durable instance-job recovery: %s",
                sanitize_error(str(exc)),
            )


async def _recover_migrations_once() -> tuple[int, int]:
    """Reconcile durable migration jobs and deliver their audit outbox."""
    from app.services.migrations.orchestrator import (
        drain_migration_audits,
        recover_migration_jobs,
    )

    recovered = await recover_migration_jobs()
    delivered = await drain_migration_audits()
    return recovered, delivered


async def _migration_recovery_loop(interval_seconds: int) -> None:
    """Keep leases, retention transitions, reconciliation, and audits moving."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await _recover_migrations_once()
        except Exception as exc:  # noqa: BLE001 - a later lease sweep retries safely
            logger.warning(
                "Could not run Migration Center recovery: %s",
                sanitize_error(str(exc)),
            )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler for startup and shutdown."""
    # Startup
    logger.info("Starting Orcastra CMP API...")
    settings = get_settings()
    instance_operation_recovery_task = None
    migration_recovery_task = None

    from app.core.request_security import (
        keep_frontend_peers_fresh,
        own_address,
        refresh_frontend_peers,
        untrusted_own_network_warning,
    )

    proxy_warning = untrusted_own_network_warning(settings.trusted_proxy_cidrs, own_ip=own_address())
    if proxy_warning:
        logger.warning(proxy_warning)
    try:
        await asyncio.wait_for(
            asyncio.to_thread(refresh_frontend_peers, settings.frontend_proxy_hosts), timeout=5.0
        )
    except Exception:  # noqa: BLE001 - startup must not stop on a slow resolver
        pass
    # The frontend starts after the backend is healthy, so its name often resolves only later; the
    # refresh loop warns if it never does.
    frontend_peer_task = asyncio.create_task(keep_frontend_peers_fresh(settings.frontend_proxy_hosts))

    # important: the per-key budget isolates integrations from each other only while it is
    # strictly below the per-IP one. The first bucket reached refuses the request, so at or above
    # it the per-key bucket never binds and one key spends everyone else's budget. Nothing else
    # reports that, so it is checked here.
    if (
        settings.rate_limit_enabled
        and settings.rate_limit_api_key_requests > 0
        and settings.rate_limit_api_key_requests >= settings.rate_limit_requests
    ):
        logger.warning(
            "RATE_LIMIT_API_KEY_REQUESTS (%s) is not below RATE_LIMIT_REQUESTS (%s), so the "
            "per-API-key budget can never be reached and one integration can still exhaust the "
            "budget every other integration behind the same address depends on. Set it below "
            "the per-IP limit, or to 0 to disable it deliberately.",
            settings.rate_limit_api_key_requests,
            settings.rate_limit_requests,
        )

    # Pre-warm JWKS cache to avoid blocking first auth request (~5s savings). An edition that
    # verifies its own tokens never reads the identity provider's keys.
    if settings.auth_enabled and settings.authentik_issuer and current_edition().token_verifier is None:
        try:
            from app.core.auth import _jwks_client
            await _jwks_client.warm_up(settings)
        except Exception as jwks_err:
            logger.warning(f"JWKS pre-warm failed (will lazy-load on first request): {jwks_err}")
    
    # Verify PostgreSQL is reachable and Alembic-managed (migrations run in the entrypoint)
    try:
        from app.core.database import init_db
        await init_db()
        logger.info("PostgreSQL database ready")
    except Exception as db_err:
        logger.warning(f"Could not verify database schema: {db_err}")

    # The activity sink copies every audit record into the task journal. Started here, before
    # the Vault connect below, so the lxd.connection.* records that connect emits are journaled.
    try:
        if settings.task_journal_enabled:
            from app.core.database import async_session_maker
            from app.services.task_journal.sink import get_journal_sink

            get_journal_sink().start(asyncio.get_running_loop(), async_session_maker)
            logger.info("Task journal activity sink started")
    except Exception as sink_err:
        logger.error("Could not start the task journal sink: %s", sink_err, exc_info=True)

    # Initialize LXD service and check connections
    try:
        lxd_service = get_lxd_service()
        
        # Initialize Vault connection and cache cluster list (don't connect all clusters at startup)
        if settings.vault_enabled and settings.vault_token:
            try:
                from app.services.lxd_cert_manager import LXDCertificateManager
                from app.core.vault_client import get_vault_client
                from app.core.cache import get_cache_manager
                
                vault_client = get_vault_client(settings.vault_addr, settings.vault_token)
                cert_manager = LXDCertificateManager(
                    vault_client=vault_client,
                    clusters_path=settings.vault_clusters_path
                )
                
                # List clusters from Vault, off the loop: the LIST carries a 13 s budget and
                # the health probe must keep answering while it runs.
                cluster_ids = await asyncio.to_thread(cert_manager.list_clusters)

                # important: an empty list from a Vault that never answered is not an empty
                # registry. list_clusters cannot raise (its callers depend on a list), and a sealed
                # Vault answers 503 to LIST. Syncing that empty list would set the whitelist to the
                # empty set, and get_node_names() intersects against it, so every cluster would
                # vanish from the API even after the metrics collector reconnects one.
                if vault_status.registry_readable() is False:
                    logger.error(
                        "Vault did not answer the cluster registry read. Not syncing the "
                        "registered-cluster whitelist, because an empty list here would hide "
                        "every cluster rather than report the fault. Check whether Vault is "
                        "sealed."
                    )
                    cluster_ids = []
                else:
                    logger.info(f"Found {len(cluster_ids)} registered clusters in Vault")
                    # Sync registered cluster whitelist into connection_manager
                    # to ensure get_node_names() only returns registered nodes
                    lxd_service.connection_manager.sync_registered_clusters(cluster_ids)
                
                # Connect every registered cluster in parallel, so they are connected again after a
                # container restart.
                
                async def _connect_cluster(cluster_id: str) -> tuple[str, bool, str | None]:
                    """Connect to a single cluster; returns (id, success, error)."""
                    try:
                        connected, error_msg = await asyncio.to_thread(
                            cert_manager.verify_connection, cluster_id
                        )
                        if connected:
                            cluster_info = await asyncio.to_thread(
                                cert_manager.get_cluster_info, cluster_id
                            )
                            cert_data = await asyncio.to_thread(
                                cert_manager.get_cluster_certificate, cluster_id
                            )
                            lxd_service.connection_manager.connect_with_vault_cert(
                                cluster_id=cluster_id,
                                endpoint=cluster_info["metadata"]["endpoint"],
                                cert_content=cert_data["client.crt"],
                                key_content=cert_data["client.key"],
                                verify=False
                            )
                            logger.info(f"Connected to cluster: {cluster_id}")
                            return (cluster_id, True, None)
                        else:
                            logger.debug(f"Cluster {cluster_id} not authenticated: {error_msg}")
                            return (cluster_id, False, error_msg or "Not authenticated")
                    except Exception as e:
                        logger.warning(f"Could not connect cluster {cluster_id}: {e}")
                        return (cluster_id, False, str(e))
                
                results = await asyncio.gather(
                    *[_connect_cluster(cid) for cid in cluster_ids],
                    return_exceptions=True,
                )
                
                connected_count = sum(1 for r in results if isinstance(r, tuple) and r[1])
                failed_clusters = [
                    (r[0], r[2]) for r in results
                    if isinstance(r, tuple) and not r[1]
                ]
                
                logger.info(f"Startup: Connected {connected_count}/{len(cluster_ids)} clusters")
                if failed_clusters:
                    logger.info(f"Pending trust/failed clusters: {[c[0] for c in failed_clusters]}")
                        
            except Exception as vault_err:
                logger.warning(f"Could not initialize Vault clusters: {vault_err}")
        
        # important: bounded, so a dead or slow cluster cannot wedge startup. The
        # _connect_cluster pass above already filled the connection pool; this only
        # logs per-node status.
        try:
            statuses = await asyncio.wait_for(
                lxd_service.check_nodes_status_async(), timeout=30
            )
        except asyncio.TimeoutError:
            logger.warning("Node status check timed out at startup; continuing without it")
            statuses = []

        for status in statuses:
            if status.connected:
                logger.info(
                    f"Connected to LXD node: {status.name} "
                    f"(version: {status.server_version})"
                )
            else:
                logger.warning(
                    f"Could not connect to LXD node: {status.name} - {status.error}"
                )
        
        # Start background metrics collector
        try:
            from app.services.metrics_collector import start_background_collector
            await start_background_collector(lxd_service)
            logger.info("Background metrics collector started")
        except Exception as collector_err:
            logger.warning(f"Could not start background metrics collector: {collector_err}")
    
    except Exception as e:
        logger.error(f"Error during LXD service initialization: {e}")
    
    # Start metrics retention cleanup loop (purges snapshots older than 7 days)
    try:
        from app.services.metrics_history_service import run_retention_loop
        asyncio.create_task(run_retention_loop(interval_hours=6, retention_days=7))
        logger.info("Metrics retention cleanup loop started (7-day retention, every 6h)")
    except Exception as retention_err:
        logger.warning(f"Could not start metrics retention loop: {retention_err}")

    # Pre-warm the remote image catalog (Custom + Ubuntu, ~17 MB) in the
    # background so the first "Select base image" dialog open is instant.
    try:
        from app.services.remote_image_catalog import prewarm_remote_images_cache
        asyncio.create_task(asyncio.to_thread(prewarm_remote_images_cache))
        logger.info("Remote image catalog pre-warm scheduled")
    except Exception as prewarm_err:
        logger.warning(f"Could not schedule remote image catalog pre-warm: {prewarm_err}")

    # Recover custom-image imports stranded at 'importing' by a worker restart or crash. The import
    # is a detached in-process task, so without this they stay stuck until OrcaHub's 30-min deadline.
    try:
        from app.routers.image_uploads import start_import_recovery
        start_import_recovery()
        logger.info("Custom-image import recovery loop started")

        # Same guarantee for a rebuild whose driver died with the process it ran in (a kill the
        # job could not record): once its heartbeat has been silent for the stranded window, the
        # sweep fails the row, so the instance and Migration Center stop reading it as running.
        from app.routers.instance_rebuild import start_stranded_rebuild_sweep
        start_stranded_rebuild_sweep()
        logger.info("Stranded rebuild sweep started")

        # Specification changes are resumable rather than marked failed. Each row is claimed
        # through a database lease, so every API worker may run this recovery pass safely.
        resumed, create_resumed = await _recover_durable_instance_jobs_once()
        if resumed:
            logger.warning("Scheduled recovery for %d instance operation job(s)", resumed)

        # Create jobs use the same durable table but reconcile through the LXD instance
        # manager. Recovery always reads the exact project/name and any recorded operation
        # before acting; it never submits a second create.
        if create_resumed:
            logger.warning(
                "Scheduled recovery for %d durable instance create job(s)",
                create_resumed,
            )
    except Exception as recovery_err:
        logger.warning(f"Could not start import recovery loop: {recovery_err}")

    # The atomic leases make this safe in every API worker. It covers jobs whose lease belonged
    # to a process that died moments before startup and therefore was not stale in the first pass.
    instance_operation_recovery_task = asyncio.create_task(
        _durable_instance_job_recovery_loop()
    )

    # Recovery is independent from new-work admission. Turning the rollout gate off must not
    # strand leases, retained sources, audit events, or the resource fences of an existing job.
    try:
        recovered, delivered = await _recover_migrations_once()
        if recovered:
            logger.info("Scheduled recovery for %d migration job(s)", recovered)
        if delivered:
            logger.info("Delivered %d migration audit event(s)", delivered)
    except Exception as migration_recovery_err:  # noqa: BLE001
        logger.warning(
            "Could not start Migration Center recovery: %s",
            sanitize_error(str(migration_recovery_err)),
        )
    migration_recovery_task = asyncio.create_task(
        _migration_recovery_loop(settings.migration_recovery_tick_seconds)
    )

    # Same recovery guarantee for stranded custom-ISO imports (see iso_uploads.py).
    try:
        from app.routers.iso_uploads import start_import_recovery as start_iso_import_recovery
        start_iso_import_recovery()
        logger.info("Custom-ISO import recovery loop started")
    except Exception as iso_recovery_err:
        logger.warning(f"Could not start ISO import recovery loop: {iso_recovery_err}")

    # Reclaim expired upload sessions on a timer.
    #
    # important: the sweep must not depend on create_upload. The active-session cap is per API
    # key, so a key whose slots are held by dead rows has every create refused before it could
    # trigger a sweep that would free them.
    try:
        from app.routers.image_uploads import start_expiry_sweep
        from app.routers.iso_uploads import start_expiry_sweep as start_iso_expiry_sweep
        start_expiry_sweep()
        start_iso_expiry_sweep()
        logger.info("Upload expiry sweeps started")

        # Webhook delivery. Every worker runs it: rows are claimed with FOR UPDATE SKIP LOCKED,
        # so workers pulling from the same queue do not race, and a row whose worker died
        # mid-delivery is recovered by the reaper.
        if settings.extensions_enabled:
            from app.core.database import async_session_maker
            from app.routers.integrations import get_vault_integrations_client
            from app.services.webhooks.dispatcher import start_dispatcher

            start_dispatcher(async_session_maker, get_vault_integrations_client)
            logger.info("Webhook dispatcher started")

            # The request path refuses a suspended or missing installation from a cached
            # snapshot; this sweep narrows a grant after the organization loses a cluster and
            # reclaims a credential whose row is gone. Both passes are idempotent, so every worker
            # runs it without a leader lock.
            from app.services.extension_reconcile import start_reconcile_sweep

            start_reconcile_sweep(
                async_session_maker,
                get_vault_integrations_client,
                interval=float(settings.extension_reconcile_interval_seconds),
            )
            logger.info(
                "Extension reconcile sweep started (%ss)",
                settings.extension_reconcile_interval_seconds,
            )
    except Exception as sweep_err:
        # Logged and swallowed: a background task failing to start must not stop the API from
        # serving.
        logger.warning(f"Could not start a background task: {sweep_err}", exc_info=True)

    # Each background subsystem from here on gets its own try, so a failure is logged under that
    # subsystem's name and does not keep the ones after it from starting.
    try:
        if settings.snapshot_schedules_enabled:
            from app.core.database import async_session_maker
            from app.services.snapshots.schedule_scheduler import start_scheduler

            # Every worker runs this; rows are claimed with FOR UPDATE SKIP LOCKED. No leader is
            # elected because the Redis lease fails open: during a Redis outage every worker would
            # believe it leads and each schedule would fire once per worker.
            start_scheduler(
                async_session_maker,
                get_lxd_service,
                interval=float(settings.snapshot_schedule_tick_seconds),
            )
            logger.info(
                "Snapshot schedule loop started (%ss)", settings.snapshot_schedule_tick_seconds
            )
    except Exception as schedule_err:
        logger.error("Could not start the snapshot schedule loop: %s", schedule_err, exc_info=True)

    # Registration generations (services/cluster_generations.py): adopt every cluster registered
    # before they existed, once, then close adoption. Every worker tries; the work is idempotent.
    try:
        from app.services import cluster_generations

        # No Vault, no registry: nothing was ever registered, and nothing can be adopted.
        if settings.key_grant_generations and get_lxd_service().cert_manager is not None:
            cluster_generations.start_backfill(lambda: get_lxd_service().cert_manager.read_registry(False))
    except Exception as generations_err:
        logger.error("Could not start the registration generation backfill: %s", generations_err, exc_info=True)

    # Project deletes their request could not settle (unknown outcome, or a worker that died
    # between sending the DELETE and reading the answer). Every worker sweeps; rows are leased.
    try:
        from app.core.database import async_session_maker
        from app.services.project_delete_sweeper import start_project_delete_sweeper

        start_project_delete_sweeper(get_lxd_service, async_session_maker)
        logger.info("Project delete sweeper started")
    except Exception as sweeper_err:
        logger.error("Could not start the project delete sweeper: %s", sweeper_err, exc_info=True)

    # Approved cluster access requests: deliver them to OrcaHub and settle them when the member row
    # arrives. Every worker sweeps; rows are leased.
    try:
        from app.core.database import async_session_maker
        from app.services.cluster_access.sweeper import start_cluster_access_sweeper

        start_cluster_access_sweeper(async_session_maker)
        logger.info("Cluster access sweeper started")
    except Exception as access_err:
        logger.error("Could not start the cluster access sweeper: %s", access_err, exc_info=True)

    # Keys and certificates of people who were removed (services/ended_access.py). Rows are leased.
    try:
        from app.core.database import async_session_maker
        from app.services.ended_access import start_ended_access_loop

        start_ended_access_loop(async_session_maker)
        logger.info("Ended access loop started")
    except Exception as ended_err:
        logger.error("Could not start the ended access loop: %s", ended_err, exc_info=True)

    # Tenant terms: one worker (Redis lease) records each paid-term boundary as it passes. The
    # boundary is enforced by the grant query whether or not this runs; this keeps the trail.
    try:
        from app.core.database import async_session_maker
        from app.services.tenant_term_sweeper import start_tenant_term_sweeper

        start_tenant_term_sweeper(async_session_maker)
        logger.info("Tenant term sweeper started")
    except Exception as term_err:
        logger.error("Could not start the tenant term sweeper: %s", term_err, exc_info=True)

    # My Keys expiry: one worker (Redis lease) revokes a key's cluster credential once its expiry
    # passes. A client can replace its own certificate, so the certificate's date alone binds nothing.
    try:
        from app.core.database import async_session_maker
        from app.routers.my_keys import get_vault_keys_client
        from app.services.lxd_service import get_lxd_service as _lxd_service
        from app.services.my_keys_expiry import start_my_keys_expiry

        start_my_keys_expiry(async_session_maker, _lxd_service, get_vault_keys_client)
        logger.info("My Keys expiry sweeper started")
    except Exception as expiry_err:
        logger.error("Could not start the My Keys expiry sweeper: %s", expiry_err, exc_info=True)

    # Tenant rule audit: one worker (Redis lease) reports access rules naming a project or instance
    # that is gone. Report only; a partner removes a rule from Tenant Access.
    try:
        from app.core.database import async_session_maker
        from app.services.tenant_rule_audit import start_tenant_rule_audit

        start_tenant_rule_audit(
            async_session_maker,
            # The bound method, called off the loop by the audit (asyncio.to_thread): get_client
            # can revalidate and rebuild a pooled connection, which must never block the loop.
            get_lxd_service().connection_manager.get_client,
            float(settings.tenant_rule_audit_interval_seconds),
        )
        logger.info("Tenant rule audit started (%ss)", settings.tenant_rule_audit_interval_seconds)
    except Exception as audit_err:
        logger.error("Could not start the tenant rule audit: %s", audit_err, exc_info=True)

    # Release notice: one worker (Redis lease) reads the public release manifest twice a day and
    # Administrators are told when the running version is out of date (services/release_check/).
    try:
        from app.services.release_check.service import start_release_check

        start_release_check()
        logger.info("Release check started (enabled=%s)", settings.release_check_enabled)
    except Exception as release_err:
        logger.error("Could not start the release check: %s", release_err, exc_info=True)

    # Kernel CVE status: one worker (Redis lease) reads Ubuntu's record of each tracked kernel CVE
    # every KERNEL_CVE_FEED_INTERVAL_HOURS, so the verdicts follow Ubuntu (services/kernel_cve_feed/).
    try:
        from app.services.kernel_cve_feed.service import start_kernel_cve_feed

        start_kernel_cve_feed()
        logger.info("Kernel CVE feed started (enabled=%s)", settings.kernel_cve_feed_enabled)
    except Exception as cve_feed_err:
        logger.error("Could not start the kernel CVE feed: %s", cve_feed_err, exc_info=True)

    # Hypervisor releases: one worker (Redis lease) reads the newest LXD and Incus release on each
    # track, so a Cluster card says whether its own track has a newer one (services/hypervisor_releases/).
    try:
        from app.services.hypervisor_releases.service import start_hypervisor_release_check

        start_hypervisor_release_check()
        logger.info("Hypervisor release check started (enabled=%s)", settings.hypervisor_release_check_enabled)
    except Exception as hv_release_err:
        logger.error("Could not start the hypervisor release check: %s", hv_release_err, exc_info=True)

    # Template placeholders and short secrets: reported by name at every start (and in Host
    # Health), never refused, because a new SECRET_KEY invalidates every API key.
    try:
        from app.core import secret_hygiene

        secret_hygiene.report_at_startup()
    except Exception as hygiene_err:
        logger.error("Could not check the deployment's secrets: %s", hygiene_err, exc_info=True)

    # The backend's own Vault token: one worker (Redis lease) renews it before it lapses, and every
    # worker reports a refused token as an operational event.
    try:
        from app.services import vault_token_renewal

        vault_token_renewal.start()
        logger.info("Vault token renewal started (enabled=%s)", settings.vault_token_renew_enabled)
    except Exception as renewal_err:
        logger.error("Could not start the Vault token renewal: %s", renewal_err, exc_info=True)

    # Cluster certificate expiry events: one worker (Redis lease) every six hours.
    try:
        from app.services import cert_expiry_events

        cert_expiry_events.start()
    except Exception as expiry_err:
        logger.error("Could not start the certificate expiry events: %s", expiry_err, exc_info=True)

    # Host Health: one worker (Redis lease) re-checks Vault, logging, the IdP, Postgres, Redis and
    # disk every HOST_HEALTH_INTERVAL_SECONDS.
    try:
        from app.services.host_health import start_host_health_loop

        start_host_health_loop()
        logger.info("Host Health collector started (%ss)", settings.host_health_interval_seconds)
    except Exception as host_health_err:
        logger.error("Could not start the Host Health collector: %s", host_health_err, exc_info=True)

    # The task journal follower (one worker, elected on a Postgres advisory lock) and the prune
    # loop (every worker, one wins each pass).
    try:
        if settings.task_journal_enabled:
            from app.core.database import DATABASE_URL, async_session_maker
            from app.services.task_journal.follower import start_follower
            from app.services.task_journal.prune import start_prune_loop

            start_follower(
                async_session_maker,
                get_lxd_service,
                retry_seconds=settings.task_journal_follower_retry_seconds,
                database_url=DATABASE_URL,
            )
            start_prune_loop(async_session_maker)
            logger.info(
                "Task journal follower standing by (retry %ss) and prune loop started",
                settings.task_journal_follower_retry_seconds,
            )
    except Exception as journal_err:
        logger.error("Could not start the task journal follower: %s", journal_err, exc_info=True)

    # Sign-in history retention: every worker runs the loop, one wins each daily pass.
    try:
        from app.core.database import async_session_maker
        from app.services.account_sign_ins import start_prune_loop as start_sign_in_prune_loop

        start_sign_in_prune_loop(async_session_maker)
    except Exception as sign_in_prune_err:
        logger.error("Could not start the sign-in history prune loop: %s", sign_in_prune_err, exc_info=True)

    # Removing the LXD trust entries of certificates the dashboard replaced. Every worker runs the
    # loop; a per-cluster Postgres lock decides who acts on a cluster each pass, and each worker
    # also moves its own pooled connection onto the current certificate first.
    try:
        if settings.lxd_trust_cleanup_enabled and settings.vault_enabled:
            from app.core.database import async_session_maker
            from app.services.lxd_certs.trust_cleanup import start_trust_cleanup_loop

            start_trust_cleanup_loop(
                async_session_maker, interval=float(settings.lxd_trust_cleanup_tick_seconds)
            )
            logger.info(
                "LXD trust cleanup loop started (%ss, grace %ss)",
                settings.lxd_trust_cleanup_tick_seconds,
                settings.lxd_trust_cleanup_grace_seconds,
            )
    except Exception as cleanup_err:
        logger.error("Could not start the LXD trust cleanup loop: %s", cleanup_err, exc_info=True)

    # Releasing this worker's breaker once another worker proves a cluster reachable again, so a
    # repaired cluster stops answering 503 here within seconds instead of after the trip and the
    # next healer pass. Every worker runs it; it does no I/O while nothing has failed here.
    try:
        if settings.vault_enabled:
            from app.services.lxd.breaker_sync import start_breaker_sync_loop

            start_breaker_sync_loop()
            logger.info("LXD breaker sync loop started")
    except Exception as sync_err:
        logger.error("Could not start the LXD breaker sync loop: %s", sync_err, exc_info=True)

    # Fill the admin chart's history before the first read: the legacy string key once, then
    # what Postgres holds that the store lacks. Both merge by timestamp, so neither can
    # overwrite a point the collector already wrote.
    try:
        from app.core.cache import get_cache_manager
        from app.routers.monitoring import COLLECTED_SCOPE_KEY
        from app.services.monitoring_history import history_key
        from app.services.monitoring_history_store import hydrate_from_postgres, import_previous_history

        cache = get_cache_manager()
        admin_history = history_key(COLLECTED_SCOPE_KEY)
        await import_previous_history(cache, admin_history)
        await hydrate_from_postgres(cache, admin_history)
    except Exception as hydrate_err:
        logger.warning("Monitoring history refill skipped at startup: %s", hydrate_err)
    
    # Start session tracker cleanup loop
    try:
        from app.services.session_tracker import get_session_tracker
        from app.services.session_registry import get_session_registry
        session_tracker = get_session_tracker()
        await session_tracker.start_cleanup_loop()

        # important: the Redis client is built here and nowhere else. redis.asyncio
        # binds its pool to the running loop lazily, so one created at import time
        # attaches to the wrong loop and fails intermittently under load.
        if settings.redis_enabled:
            await get_session_registry().connect(settings.redis_url)
        await session_tracker.start_publisher()
        logger.info("Session tracker cleanup loop and publisher started")
    except Exception as tracker_err:
        logger.warning(f"Could not start session tracker: {tracker_err}")
    
    # WebSocket tickets: their own block, so a failure above can never leave the store on its
    # per-process fallback while several workers serve sockets. Redis is used whenever it answers,
    # and is required with REDIS_ENABLED or more than one worker (start_ticket_stores); a required
    # store that cannot reach it refuses mints with 503 and keeps trying.
    try:
        from app.core.config import configured_worker_count
        from app.core.console_launch import get_launch_store, get_session_store
        from app.core.file_ticket import get_file_ticket_store
        from app.core.ws_ticket_store import get_ws_ticket_store, start_ticket_stores

        await start_ticket_stores(
            (get_ws_ticket_store(), get_file_ticket_store(), get_launch_store(), get_session_store()),
            redis_url=settings.redis_url,
            redis_enabled=settings.redis_enabled,
            workers=configured_worker_count(),
        )
    except Exception as ticket_err:
        logger.error("WebSocket ticket store did not start: %s", ticket_err)

    # The channels of one SPICE display meet here to share one LXD operation. Without Redis a
    # channel that cannot find its display's operation opens its own.
    try:
        from app.services.spice_session import get_spice_session_store

        if settings.redis_url:
            await get_spice_session_store().connect(settings.redis_url)
    except Exception as spice_err:
        logger.warning("SPICE session store did not start: %s", spice_err)

    # Initialize default tag categories
    try:
        from app.core.database import async_session_maker
        from app.services.tag_service import TagService
        
        async with async_session_maker() as session:
            tag_service = TagService(db=session)
            created_count = await tag_service.initialize_default_categories()
            if created_count > 0:
                logger.info(f"Initialized {created_count} default tag categories")
            else:
                logger.debug("Default tag categories already exist")
    except Exception as tag_err:
        logger.warning(f"Could not initialize tag categories: {tag_err}")
    
    # important: the MCP session manager's task group is created by run(), and Starlette does not
    # propagate lifespan into a mounted sub-app, which is how the SDK would normally start it.
    # Without this every MCP request raises "Task group is not initialized".
    _mcp_stack = AsyncExitStack()
    _mcp_manager = getattr(app.state, "mcp_session_manager", None)
    if _mcp_manager is not None:
        try:
            await _mcp_stack.enter_async_context(_mcp_manager.run())
            logger.info("MCP session manager started")
        except Exception as mcp_err:
            logger.error(f"MCP session manager failed to start: {mcp_err}")

    edition = current_edition()
    if edition.on_startup is not None:
        await edition.on_startup(app)

    logger.info("Orcastra CMP API started successfully")
    
    yield

    if edition.on_shutdown is not None:
        try:
            await edition.on_shutdown(app)
        except Exception as edition_stop_err:  # noqa: BLE001 - the rest of shutdown must still run
            logger.warning("Edition %s did not stop cleanly: %s", edition.name, edition_stop_err)

    # Guarded because this runs before the rest of shutdown: an exception escaping here would skip
    # the database close and the background collectors below.
    try:
        await _mcp_stack.aclose()
    except Exception as mcp_stop_err:
        logger.warning(f"MCP session manager did not stop cleanly: {mcp_stop_err}")

    # Shutdown
    logger.info("Shutting down Orcastra CMP API...")
    # Before the journal writers below stop: these become rows of the activity log.
    flush_failed_reads()

    # First, while the database is open: a rebuild cut off here records its interruption, so its
    # instance is not held until the stranded sweep (instance_rebuild.interrupt_running_rebuilds).
    try:
        from app.routers.instance_rebuild import interrupt_running_rebuilds
        interrupted = await interrupt_running_rebuilds()
        if interrupted:
            logger.warning("Interrupted %d running rebuild(s) on shutdown", interrupted)
    except Exception as exc:  # noqa: BLE001 - shutting down; the stranded sweep is the fallback
        logger.warning("Could not interrupt running rebuilds on shutdown: %s", exc)

    frontend_peer_task.cancel()
    await asyncio.gather(frontend_peer_task, return_exceptions=True)

    if instance_operation_recovery_task is not None:
        instance_operation_recovery_task.cancel()
        await asyncio.gather(instance_operation_recovery_task, return_exceptions=True)

    if migration_recovery_task is not None:
        migration_recovery_task.cancel()
        await asyncio.gather(migration_recovery_task, return_exceptions=True)

    # Stop the task journal writers first: the follower releases its lock so another worker can
    # take over, and the sink drains before the database engine below is disposed.
    try:
        from app.services.task_journal.follower import stop_follower
        from app.services.task_journal.prune import stop_prune_loop
        from app.services.task_journal.sink import get_journal_sink

        await stop_follower()
        stop_prune_loop()
        await get_journal_sink().stop()
        logger.info("Task journal follower, prune loop and sink stopped")
    except Exception:
        pass
    try:
        from app.services.account_sign_ins import stop_prune_loop as stop_sign_in_prune_loop

        stop_sign_in_prune_loop()
    except Exception:
        pass

    # Close archive service client
    try:
        from app.services.archive_service import _archive_service
        if _archive_service is not None:
            await _archive_service.close()
            logger.info("Archive service client closed")
    except Exception:
        pass
    
    # Stop the project delete sweeper and cancel the announcements still running. Before the
    # database closes: they hold sessions of their own. A row left mid-way stays leased until its
    # lease runs out, then any worker finishes it.
    try:
        from app.services.project_delete_sweeper import stop_project_delete_sweeper
        await stop_project_delete_sweeper()
    except Exception:
        pass
    try:
        from app.services.host_health import stop_host_health_loop
        await stop_host_health_loop()
    except Exception:
        pass
    try:
        from app.services import vault_token_renewal
        await vault_token_renewal.stop()
    except Exception:
        pass
    try:
        from app.services import cert_expiry_events
        await cert_expiry_events.stop()
    except Exception:
        pass
    try:
        from app.services.cluster_access.sweeper import stop_cluster_access_sweeper
        await stop_cluster_access_sweeper()
    except Exception:
        pass
    try:
        from app.services.ended_access import stop_ended_access_loop
        await stop_ended_access_loop()
    except Exception:
        pass
    try:
        from app.services.tenant_term_sweeper import stop_tenant_term_sweeper
        await stop_tenant_term_sweeper()
    except Exception:
        pass
    try:
        from app.services.my_keys_expiry import stop_my_keys_expiry
        await stop_my_keys_expiry()
    except Exception:
        pass
    try:
        from app.services.release_check.service import stop_release_check
        await stop_release_check()
    except Exception:
        pass
    try:
        from app.services.kernel_cve_feed.service import stop_kernel_cve_feed
        await stop_kernel_cve_feed()
    except Exception:
        pass
    try:
        from app.services.hypervisor_releases.service import stop_hypervisor_release_check
        await stop_hypervisor_release_check()
    except Exception:
        pass
    try:
        from app.services.tenant_rule_audit import stop_tenant_rule_audit
        await stop_tenant_rule_audit()
    except Exception:
        pass
    try:
        from app.services import cluster_generations
        await cluster_generations.stop_backfill()
    except Exception:
        pass
    try:
        from app.services import project_deletion
        await project_deletion.shutdown()
    except Exception:
        pass

    # Close database connection
    try:
        from app.core.database import close_db
        await close_db()
        logger.info("Database connection closed")
    except Exception:
        pass
    
    # Stop background collector
    try:
        from app.services.metrics_collector import stop_background_collector
        stop_background_collector()
        logger.info("Background metrics collector stopped")
    except Exception:
        pass

    # Cancel stale-while-revalidate reads still in flight
    try:
        from app.core import swr
        await swr.shutdown()
    except Exception:
        pass

    # Cancel waiters that clear caches when an accepted LXD operation settles
    try:
        from app.services import settle_invalidation
        await settle_invalidation.shutdown()
    except Exception:
        pass
    
    # Stop session tracker cleanup
    try:
        from app.services.session_tracker import get_session_tracker
        from app.services.session_registry import get_session_registry
        tracker = get_session_tracker()
        tracker.stop_cleanup()
        tracker.stop_publisher()
        await get_session_registry().aclose()
        from app.core.console_launch import get_launch_store, get_session_store
        from app.core.file_ticket import get_file_ticket_store
        from app.core.ws_ticket_store import get_ws_ticket_store
        from app.services.spice_session import get_spice_session_store

        await get_ws_ticket_store().aclose()
        await get_file_ticket_store().aclose()
        await get_launch_store().aclose()
        await get_session_store().aclose()
        await get_spice_session_store().aclose()
        logger.info("Session tracker cleanup and publisher stopped")
    except Exception:
        pass

    try:
        from app.services.lxd_certs.trust_cleanup import stop_trust_cleanup_loop
        stop_trust_cleanup_loop()
    except Exception:
        pass

    try:
        from app.services.lxd.breaker_sync import stop_breaker_sync_loop
        stop_breaker_sync_loop()
    except Exception:
        pass

    # Stop the snapshot schedule loop so it does not hold a session while the process tears down.
    try:
        from app.services.snapshots.schedule_scheduler import stop_scheduler
        await stop_scheduler()
        logger.info("Snapshot schedule loop stopped")
    except Exception:
        pass

    # Tear down the LXD events hub (per-node upstream WebSockets + tasks)
    try:
        from app.services.lxd.events_hub import get_events_hub
        await get_events_hub().shutdown()
        logger.info("LXD events hub stopped")
    except Exception:
        pass


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = get_settings()
    
    # API docs are served only with DEBUG=true.
    is_debug = settings.debug if hasattr(settings, 'debug') else False
    
    app = FastAPI(
        title=settings.api_title,
        version=settings.app_version,
        description="""
## Orcastra CMP API

A unified REST API for managing virtual machines across multiple nodes.

This API uses certificate-based authentication to connect to nodes.
Ensure your client certificates are properly configured.
        """,
        docs_url="/docs" if is_debug else None,
        redoc_url="/redoc" if is_debug else None,
        openapi_url="/openapi.json" if is_debug else None,
        lifespan=lifespan,
    )
    
    # An edition refuses settings it cannot run safely before anything is mounted.
    edition = current_edition()
    if edition.validate_settings is not None:
        edition.validate_settings(settings)

    # CORS origins come from the environment. "*" uses the custom middleware below so that
    # credentials still work.
    cors_origins = settings.get_cors_origins()

    # important: with AUTH_ENABLED=false every caller is an Administrator (core/rbac.py). That is a
    # development switch, so production refuses it the same way it refuses wildcard CORS.
    if not settings.auth_enabled and not is_debug:
        import logging as _logging
        _logging.getLogger(__name__).error(
            "SECURITY: AUTH_ENABLED=false is not allowed in production (DEBUG=false): every caller "
            "would act as an Administrator. Refusing to start."
        )
        raise RuntimeError(
            "AUTH_ENABLED=false is forbidden in production. Set DEBUG=true for development or "
            "configure the identity provider and set AUTH_ENABLED=true."
        )

    # important: wildcard CORS with credentials leaks credentials to any origin, so it is
    # refused unless DEBUG=true, alone or next to other origins.
    if "*" in cors_origins and not is_debug:
        import logging as _logging
        _logging.getLogger(__name__).error(
            "SECURITY: CORS_ORIGINS='*' is not allowed in production (DEBUG=false). "
            "Set CORS_ORIGINS to explicit allowed origins. Refusing to start."
        )
        raise RuntimeError(
            "CORS_ORIGINS='*' is forbidden in production. "
            "Set DEBUG=true for development or specify explicit CORS_ORIGINS."
        )

    # Added first, so it is the innermost: see middleware/body_limit.py.
    app.add_middleware(RequestBodyLimitMiddleware)

    # A redirect names a path, so a caller on https is never sent to http.
    app.add_middleware(RelativeRedirectMiddleware)

    if cors_origins == ["*"]:
        # Wildcard CORS with credentials needs a middleware that echoes the request origin back.
        # Reached only with DEBUG=true (refused above otherwise).
        @app.middleware("http")
        async def cors_allow_all_with_credentials(request: Request, call_next):
            # Handle preflight requests
            if request.method == "OPTIONS":
                origin = request.headers.get("origin", "*")
                response = JSONResponse(content={}, status_code=200)
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Access-Control-Allow-Credentials"] = "true"
                response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, PATCH, OPTIONS"
                response.headers["Access-Control-Allow-Headers"] = request.headers.get(
                    "access-control-request-headers", "*"
                )
                response.headers["Access-Control-Max-Age"] = "86400"
                return response
            
            # Handle actual requests
            response = await call_next(request)
            origin = request.headers.get("origin")
            if origin:
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Access-Control-Allow-Credentials"] = "true"
            return response
    else:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
            allow_headers=["*"],
            expose_headers=["*"],
        )
    
    # A binary download is already compressed or not worth the CPU (an image export is a whole
    # disk), and compressing it drops the Content-Length a caller checks a cut stream against.
    app.add_middleware(
        # Level 5: about the size of level 9 on these bodies for a fraction of the CPU, which here
        # is time the event loop spends answering nobody else.
        GZipMiddleware, minimum_size=1000, compresslevel=5,
        exclude_content_types=(*DEFAULT_EXCLUDED_CONTENT_TYPES, "application/octet-stream"),
    )
    
    # Block scanner probes and enforce IP plus subnet-aware throttling before routing
    app.add_middleware(RequestSecurityMiddleware, settings=settings)

    # The same, per client IP, for terminal and console socket upgrades, which the HTTP limiter
    # never sees. Before routing, so an over-budget client never reaches a ticket lookup.
    app.add_middleware(InteractiveSocketLimitMiddleware, settings=settings)
    
    # Add Access Log middleware (logs HTTP requests in structured JSON)
    app.add_middleware(
        AccessLogMiddleware,
        service_name="orcastra-backend",
        version=settings.app_version or "0.0.0"
    )
    
    # The reader's byte units for size text the server writes (core/units.py). Exception handlers
    # run inside it, so a refusal's sizes follow the reader too.
    app.add_middleware(ByteUnitsMiddleware)

    # Full features an edition does not offer answer 404 here, inside the request ID and security
    # headers so the refusal carries both, and before auth or any route runs.
    if edition.blocked_path_prefixes:
        from app.middleware.edition_paths import EditionBlockedPaths

        app.add_middleware(EditionBlockedPaths, prefixes=edition.blocked_path_prefixes)

    # Request IDs. Added after the access log so it wraps it and the ID exists when the access
    # log runs (the last middleware added is the outermost).
    app.add_middleware(RequestIdMiddleware)
    
    # Security headers wrap the security and logging middleware, so blocked responses get them too.
    app.add_middleware(SecurityHeadersMiddleware)

    # Outermost of all: see middleware/stream_cut.py for why a cut download needs this.
    app.add_middleware(StreamCutMiddleware)
    
    # Register routers
    app.include_router(vms_router, prefix=settings.api_prefix)
    app.include_router(images_router, prefix=settings.api_prefix)
    app.include_router(nodes_router, prefix=settings.api_prefix)
    app.include_router(projects_router, prefix=settings.api_prefix)
    app.include_router(tags_router, prefix=settings.api_prefix)
    app.include_router(system_router, prefix=settings.api_prefix)
    app.include_router(host_health_router, prefix=settings.api_prefix)
    from app.routers.release_status import router as release_status_router
    app.include_router(release_status_router, prefix=settings.api_prefix)
    
    # LXD Feature Routers
    app.include_router(instances_router, prefix=settings.api_prefix)
    from app.routers.instance_specifications import router as instance_specifications_router
    app.include_router(instance_specifications_router, prefix=settings.api_prefix)
    app.include_router(profiles_router, prefix=settings.api_prefix)
    app.include_router(networks_router, prefix=settings.api_prefix)
    app.include_router(network_acls_router, prefix=settings.api_prefix)
    app.include_router(ipam_router, prefix=settings.api_prefix)
    app.include_router(storage_pools_router, prefix=settings.api_prefix)
    app.include_router(storage_volumes_router, prefix=settings.api_prefix)
    app.include_router(lxd_operations_router, prefix=settings.api_prefix)
    app.include_router(lxd_warnings_router, prefix=settings.api_prefix)
    app.include_router(lxd_server_router, prefix=settings.api_prefix)
    app.include_router(identities_router, prefix=settings.api_prefix)
    app.include_router(groups_router, prefix=settings.api_prefix)
    app.include_router(my_keys_router, prefix=settings.api_prefix)
    
    # Integrations Router (External Apps - Orcahub)
    from app.routers.integrations import router as integrations_router, external_router as integrations_external_router
    app.include_router(integrations_router, prefix=settings.api_prefix)
    app.include_router(integrations_external_router, prefix=settings.api_prefix)
    # Console links: a key mints one (integrations_console), the customer's page redeems it
    # without a login (console_launch).
    from app.routers.integrations_console import router as integrations_console_router
    from app.routers.console_launch import router as console_launch_router
    from app.routers.console_link_sockets import router as console_link_sockets_router
    app.include_router(integrations_console_router, prefix=settings.api_prefix)
    app.include_router(console_launch_router, prefix=settings.api_prefix)
    app.include_router(console_link_sockets_router, prefix=settings.api_prefix)
    # App credentials: a key reads allow-listed files (integrations_instance_credentials); an
    # Administrator keeps the allow-list (credential_sources).
    from app.routers.integrations_instance_credentials import router as instance_credentials_router
    from app.routers.credential_sources import router as credential_sources_router
    app.include_router(instance_credentials_router, prefix=settings.api_prefix)
    app.include_router(credential_sources_router, prefix=settings.api_prefix)
    # Image exports: a key holding image.export downloads a private image whole, for OrcaHub's
    # off-site copies (integrations_image_exports).
    from app.routers.integrations_image_exports import router as image_exports_router
    app.include_router(image_exports_router, prefix=settings.api_prefix)

    if settings.extensions_enabled:
        # important: the external router is included first. Both routers sit on the /extensions
        # prefix, and the authoring router owns /extensions/{slug}. In the other order an add-on
        # calling /extensions/self would match the slug route and get a 401 from a JWT
        # dependency it cannot satisfy. The installations router goes ahead of it for the same
        # reason (/extensions/installations is not an add-on). The reserved-slug list and
        # test_a_literal_route_is_not_read_as_a_slug guard the same thing.
        from app.routers.extensions_external import external_router as extensions_external_router
        from app.routers.extensions import router as extensions_router
        from app.routers.extension_installs import router as extension_installs_router
        from app.routers.extension_webhooks import router as extension_webhooks_router

        app.include_router(extensions_external_router, prefix=settings.api_prefix)
        app.include_router(extension_installs_router, prefix=settings.api_prefix)
        app.include_router(extension_webhooks_router, prefix=settings.api_prefix)
        app.include_router(extensions_router, prefix=settings.api_prefix)
        logger.info("Extensions surface enabled at %s/extensions", settings.api_prefix)

    if settings.public_openapi_enabled:
        # important: this does not re-enable the internal document. `openapi_url` above stays
        # None in production; this is a separate, curated document describing only the surface
        # an add-on may call, selected by which routes authenticate with an API key.
        from app.routers.public_docs import router as public_docs_router

        app.include_router(public_docs_router, prefix=settings.api_prefix)
        if not is_debug and not settings.public_api_base_url:
            logger.error(
                "PUBLIC_API_BASE_URL is empty, so the add-on API document has no servers entry "
                "and generated clients from it will not work. Set it to the absolute base URL "
                "integrators reach this deployment on."
            )

    if settings.mcp_enabled:
        # important: the MCP endpoint (same credential as external_router, JSON-RPC protocol) is
        # appended as a plain Route, never include_router or app.mount(). Either breaks quietly:
        #
        # 1. Lifespan. Starlette does not propagate lifespan into a mounted sub-app, so the SDK's
        #    session manager never gets its task group and every request raises "Task group is not
        #    initialized". The manager is built here and run from this app's lifespan instead.
        # 2. Rate limiting. mount() compiles to a prefix route, so a POST to the canonical path is
        #    answered with a 307 to the trailing-slash form, and the redirect and the retry each
        #    spend an IP rate-limit token in RequestSecurityMiddleware.
        # 3. Route discovery. From FastAPI 0.141 include_router stores a nested router instead of
        #    copying routes onto the parent. A plain Route stays at the top level, which keeps
        #    `test_the_mcp_server_authenticates_every_call` from passing vacuously. Releases
        #    before 0.141 flatten, so a test run on one of them passes either way.
        from app.mcp import build_mcp_route
        _mcp_route, _mcp_manager = build_mcp_route(settings)
        app.state.mcp_session_manager = _mcp_manager
        app.router.routes.append(_mcp_route)
        logger.info("MCP server mounted at %s/mcp", settings.api_prefix)
    else:
        app.state.mcp_session_manager = None

    from app.routers.image_uploads import router as image_uploads_router
    app.include_router(image_uploads_router, prefix=settings.api_prefix)

    from app.routers.iso_uploads import router as iso_uploads_router
    app.include_router(iso_uploads_router, prefix=settings.api_prefix)

    # Dashboard (JWT) ISO upload, same machinery with user-session auth
    from app.routers.iso_uploads_dashboard import router as iso_uploads_dashboard_router
    app.include_router(iso_uploads_dashboard_router, prefix=settings.api_prefix)

    # Dashboard (JWT) custom-image upload, same machinery with user-session auth
    from app.routers.image_uploads_dashboard import router as image_uploads_dashboard_router
    app.include_router(image_uploads_dashboard_router, prefix=settings.api_prefix)

    # Instance rebuild (JWT): reinstall root disk, preserve identity/config/volumes
    from app.routers.instance_rebuild import router as instance_rebuild_router
    app.include_router(instance_rebuild_router, prefix=settings.api_prefix)

    # Instance snapshots (JWT): operator rollback points, distinct from OrcaHub's paid product
    from app.routers.instance_snapshots import router as instance_snapshots_router
    app.include_router(instance_snapshots_router, prefix=settings.api_prefix)
    from app.routers.instance_snapshot_follow import router as instance_snapshot_follow_router
    app.include_router(instance_snapshot_follow_router, prefix=settings.api_prefix)
    from app.routers.snapshots_fleet import router as snapshots_fleet_router
    app.include_router(snapshots_fleet_router, prefix=settings.api_prefix)
    if settings.snapshot_schedules_enabled:
        from app.routers.snapshot_schedules import router as snapshot_schedules_router
        app.include_router(snapshot_schedules_router, prefix=settings.api_prefix)

    # Instance mobility (JWT): copy a workload to another project, member or cluster
    from app.routers.instance_mobility import router as instance_mobility_router
    app.include_router(instance_mobility_router, prefix=settings.api_prefix)

    from app.routers.migrations import router as migrations_router

    app.include_router(migrations_router, prefix=settings.api_prefix)

    # Cluster Registration Router (Vault Integration)
    app.include_router(cluster_registration_router, prefix=settings.api_prefix)
    
    # Certificate Manager Router
    from app.routers.cert_manager import router as cert_manager_router
    app.include_router(cert_manager_router, prefix=settings.api_prefix)
    
    # User Preferences Router (PostgreSQL)
    from app.routers.user_preferences import router as user_preferences_router
    app.include_router(user_preferences_router, prefix=settings.api_prefix)
    
    # Cluster Members Router (MicroCloud)
    from app.routers.cluster_members import router as cluster_members_router
    app.include_router(cluster_members_router, prefix=settings.api_prefix)

    # Security Advisories Router (host kernel exposure per cluster member)
    from app.routers.security_advisories import router as security_advisories_router
    app.include_router(security_advisories_router, prefix=settings.api_prefix)
    
    # Regions Router (Geographic overview)
    from app.routers.regions import router as regions_router
    app.include_router(regions_router, prefix=settings.api_prefix)
    
    # Monitoring Router (Real-time metrics dashboard)
    from app.routers.monitoring import router as monitoring_router, ws_router as monitoring_ws_router
    app.include_router(monitoring_router, prefix=settings.api_prefix)
    app.include_router(monitoring_ws_router, prefix=settings.api_prefix)
    
    # File Transfer Router (Upload files to LXD instances)
    from app.routers.instance_file_transfer import (
        router as instance_file_transfer_router,
        ticket_router as instance_file_ticket_router,
    )
    from app.routers.instance_files import router as instance_files_router
    app.include_router(instance_files_router, prefix=settings.api_prefix)
    app.include_router(instance_file_transfer_router, prefix=settings.api_prefix)
    app.include_router(instance_file_ticket_router, prefix=settings.api_prefix)

    # Guest credentials (passwords, users and SSH keys inside a running instance)
    from app.routers.guest_credentials import router as guest_credentials_router
    app.include_router(guest_credentials_router, prefix=settings.api_prefix)

    # Terminal Router (WebSocket terminal access)
    app.include_router(terminal_router, prefix=settings.api_prefix)

    # Events Router (WebSocket: realtime LXD operation/creation progress)
    from app.routers.events import router as events_router
    app.include_router(events_router, prefix=settings.api_prefix)

    # WebSocket tickets: the single-use credential every socket above opens with
    from app.routers.ws_tickets import router as ws_tickets_router
    app.include_router(ws_tickets_router, prefix=settings.api_prefix)

    # Task journal (the bottom panel): the socket first, then the REST routers. Mounted only
    # when the journal is on, so a deployment that turned it off has no surface at all.
    if settings.task_journal_enabled:
        from app.routers.cluster_log import router as cluster_log_router
        from app.routers.tasks import router as tasks_router
        from app.routers.tasks_ws import router as tasks_ws_router
        app.include_router(tasks_ws_router, prefix=settings.api_prefix)
        app.include_router(tasks_router, prefix=settings.api_prefix)
        app.include_router(cluster_log_router, prefix=settings.api_prefix)
        # My Keys activity reads journal rows too, so it exists only where they do.
        from app.routers.my_keys_activity import router as my_keys_activity_router
        app.include_router(my_keys_activity_router, prefix=settings.api_prefix)

    # Console Router (VGA/Graphics console access)
    from app.routers.console import router as console_router
    app.include_router(console_router, prefix=settings.api_prefix)
    from app.routers.console_actions import router as console_actions_router
    app.include_router(console_actions_router, prefix=settings.api_prefix)
    
    # Organization branding first: organizations' `/{org_id}` would otherwise take `/my-preferences`.
    from app.routers.organization_branding import router as organization_branding_router
    app.include_router(organization_branding_router, prefix=settings.api_prefix)
    from app.routers.branding import router as branding_router
    app.include_router(branding_router, prefix=settings.api_prefix)
    # Unauthenticated: the deployment default for the sign-in page and the tab (allow-listed fields).
    from app.routers.public_branding import router as public_branding_router
    app.include_router(public_branding_router, prefix=settings.api_prefix)

    # Organization Router (Three-Tier RBAC)
    from app.routers.organizations import router as organizations_router
    app.include_router(organizations_router, prefix=settings.api_prefix)

    # Asking for a cluster someone else registered, and answering
    from app.routers.cluster_access import router as cluster_access_router
    app.include_router(cluster_access_router, prefix=settings.api_prefix)

    # Break-Glass Router (least-privilege admin access to tenant console/terminal)
    from app.routers.break_glass import router as break_glass_router
    app.include_router(break_glass_router, prefix=settings.api_prefix)

    # The organization's own consent to desktop control. Mounted beside break-glass because the
    # two answer the same shape of question: who authorised this, and can they withdraw it.
    from app.routers.desktop_policy import router as desktop_policy_router
    app.include_router(desktop_policy_router, prefix=settings.api_prefix)

    # User Groups Router (Admin user assignment + Authentik sync)
    from app.routers.user_groups import router as user_groups_router
    app.include_router(user_groups_router, prefix=settings.api_prefix)

    # The caller's own access verdict. The one session route a caller with no role may reach.
    from app.routers.me import router as me_router
    app.include_router(me_router, prefix=settings.api_prefix)
    # The caller's own sign-in history, reported once per sign-in by the frontend.
    from app.routers.account_sign_ins import router as account_sign_ins_router
    app.include_router(account_sign_ins_router, prefix=settings.api_prefix)
    
    # Tenant Access Policy Router (ACL system)
    from app.routers.tenant_access import router as tenant_access_router
    app.include_router(tenant_access_router, prefix=settings.api_prefix)
    from app.routers.tenant_rule_orphans import router as tenant_rule_orphans_router
    app.include_router(tenant_rule_orphans_router, prefix=settings.api_prefix)
    
    # Archive Router (Log compression & compliance archive)
    if settings.opensearch_archive_enabled:
        from app.routers.archive import router as archive_router
        app.include_router(archive_router, prefix=settings.api_prefix)
        logger.info("Archive management API enabled")
    
    # After the Full routers, so an edition's own routes sit beside them. It adds routes only:
    # a Full feature it does not offer is refused by path (blocked_path_prefixes) instead.
    if edition.configure_app is not None:
        edition.configure_app(app, settings)

    # Health check endpoint
    @app.get("/health", tags=["Health"])
    async def health_check():
        """Liveness and dependency status. Public, and always answers 200.

        Degraded temp storage, Vault or identity provider state is reported in fields, never as a
        status code.
        """
        # important: the container healthcheck in docker-compose keys on the status, so an unhealthy
        # answer would restart the backend in a loop, and the restart clears the tmpfs and hides the
        # fault.
        from app.services.lxd import cert_files

        temp_storage = cert_files.describe_usage()
        if temp_storage.get("available") is False:
            logger.warning(
                "Backend temp storage at %s is unreadable: %s",
                temp_storage.get("path"),
                temp_storage.get("error"),
            )
        if temp_storage.get("degraded"):
            logger.warning(
                "Backend temp storage at %s%% of %s MiB (%s). LXD TLS credential writes fail "
                "when this reaches 100%%, and a failed write is not a cluster outage.",
                temp_storage.get("percent_used"),
                temp_storage.get("total_mib"),
                temp_storage.get("path"),
            )
        # This unauthenticated route publishes an allowlist. Error text can repeat the path or
        # include other filesystem details even when the `path` field itself is omitted.

        # important: a field, never a status code, for the same reason as temp_storage. A sealed
        # Vault makes the cluster registry unreadable, and from outside the process this field is
        # the only way to tell that from an empty deployment. `error` carries a class name and a
        # short reason, never a Vault address.
        vault = vault_status.snapshot()
        # The seal probe's last answer, read without asking Vault (this route must never wait on
        # it). None until something has probed: the dashboard's status poll or a cluster route.
        last_probe = vault_probe.peek()
        vault["probe"] = (
            {"state": last_probe.state, "checked_at": last_probe.checked_at} if last_probe else None
        )
        # The token probe's last answer, its state only (never the lifetime). "refused" is the
        # outage a sealed-Vault check misses: Vault healthy, the dashboard's token expired.
        last_token = vault_token.peek()
        vault["token"] = (
            {"state": last_token.state, "checked_at": last_token.checked_at} if last_token else None
        )
        if vault.get("registry_readable") is False:
            if vault.get("registry_source") == "last_known":
                logger.error(
                    "Vault cluster registry is unreadable (%s); the last known registry is being "
                    "served until Vault answers again. Check whether Vault is sealed or the "
                    "token's policy denies LIST on the clusters path.",
                    vault.get("error"),
                )
            else:
                logger.error(
                    "Vault cluster registry is unreadable (%s) and nothing is known. Every cluster "
                    "will appear absent until this clears; check whether Vault is sealed.",
                    vault.get("error"),
                )
        # important: "service" is an identifier monitoring keys on, and Authentik registers
        # the same string as the OAuth2 audience. It does not follow the product name.
        # important: the build identity here is the version only, which `/` already publishes.
        # The build commit and date stay behind a credential, on the integrations validate and
        # whoami responses.
        return {
            "status": "healthy",
            "service": "orcastra-dashboard-api",
            **build_identity.public(),
            "temp_storage": cert_files.public_usage(temp_storage),
            "vault": vault,
            # Whether signed-in requests are being verified from keys the IdP could not refresh,
            # and for how long. A field, never a status, like `vault`: the error is a class name.
            "identity_provider": _identity_provider_health(),
            **_edition_health(),
        }

    def _edition_health() -> Dict[str, Any]:
        # Nested and guarded: this route always answers 200 with Full's fields intact.
        if edition.health_fields is None:
            return {}
        try:
            return {"edition": {"name": edition.name, **edition.health_fields()}}
        except Exception as exc:  # noqa: BLE001 - a broken edition field must not fail liveness
            logger.warning("Edition %s health fields failed: %s", edition.name, type(exc).__name__)
            return {"edition": {"name": edition.name, "error": type(exc).__name__}}
    
    def _identity_provider_health() -> Dict[str, Any]:
        settings = get_settings()
        if not (settings.auth_enabled and settings.authentik_issuer):
            return {"enabled": False}
        from app.core.auth import _jwks_client

        return {"enabled": True, **_jwks_client.snapshot(settings)}

    # Root endpoint
    @app.get("/", tags=["Root"])
    async def root():
        """Root endpoint with API information."""
        # The version only: the build commit and date would name the exact source an
        # unauthenticated caller is talking to. Clients and the footer read the version.
        #
        # Read through build_identity rather than `settings.app_version`, so `/` and `/health`
        # answer the same value (null on an unstamped build).
        response = {
            "name": settings.api_title,
            **build_identity.public(),
            "health": "/health",
        }
        if is_debug:
            response["docs"] = "/docs"
        return response
    
    # A request to an API-key route without its key answers 401 even when its body is not JSON.
    app.add_exception_handler(RequestValidationError, key_first_validation_handler)

    @app.exception_handler(StarletteHTTPException)
    async def sanitized_http_exception_handler(request: Request, exc: StarletteHTTPException):
        """Answer server faults with a reference instead of the exception text.

        important: many handlers do `raise HTTPException(status_code=500, detail=str(e))`, and
        the frontend surfaces `detail` verbatim as `error.message`. The text comes from pylxd,
        requests, asyncpg and hvac, and carries control-plane URLs and ports, certificate names,
        backend filesystem paths, Vault paths and SQL fragments, on routes a tenant can reach.

        Only 5xx is rewritten: a 4xx describes the caller's own request and is the message an
        integrator needs. The full text still reaches the server log, tied to the reference the
        client is given.
        """
        if exc.status_code < 500:
            # A handler that turns any exception into a 4xx can hand a database error to the
            # caller; its DETAIL may quote a whole row, server-set columns included.
            if isinstance(exc.detail, str):
                exc.detail = redact_database_values(exc.detail)
            elif isinstance(exc.detail, dict) and isinstance(exc.detail.get("message"), str):
                exc.detail = {**exc.detail, "message": redact_database_values(exc.detail["message"])}
            if isinstance(exc.detail, dict):
                return JSONResponse(
                    client_error_body(exc.detail),
                    status_code=exc.status_code,
                    headers=getattr(exc, "headers", None),
                )
            return await http_exception_handler(request, exc)

        # A route's broad handler also catches the refusal raised inside its own try, and answers it
        # as a 500. The refusal was the answer.
        refusal = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
        if exc.status_code == 500 and isinstance(refusal, StarletteHTTPException) and refusal.status_code != 500:
            return await sanitized_http_exception_handler(request, refusal)

        reference, full = reference_for(exc)
        # A WebSocket route reaches this handler too, and its connection has no method.
        method = getattr(request, "method", "WEBSOCKET")
        # important: many routes turn every exception into a 500. When an outage is on the chain
        # (a silent cluster, a full pool, an unreadable Vault) that is what is answered. The log
        # keeps the full text against the reference.
        cause = cause_of(exc) if exc.status_code == 500 else None
        if isinstance(cause, LXDLocalStorageError):
            return await lxd_local_storage_error_handler(request, cause)
        if cause is None and exc.status_code == 500 and (refused := refusal_behind(exc)) is not None:
            logger.warning("Refused %s on %s %s: %s", reference, method, request.url.path, full)
            return await sanitized_http_exception_handler(request, refused)
        if cause is not None:
            changes = method not in ("GET", "HEAD", "OPTIONS")
            # A refused Vault token is told apart by asking Vault, so that one leaves the loop.
            outage = (
                await asyncio.to_thread(outage_from, cause, changes_something=changes)
                if isinstance(cause, VaultClientError)
                else outage_from(cause, changes_something=changes)
            )
            full = f"{full}; caused by {type(cause).__name__}: {cause}"
            if outage is not None:
                exc = StarletteHTTPException(
                    status_code=outage.status_code,
                    detail=outage.detail,
                    headers={**(getattr(exc, "headers", None) or {}), **outage.headers} or None,
                )
        # A 502/503/504 here is an answer this application chose (a cluster known to be down, a
        # saturated proxy), so it logs at WARNING: at ERROR, one caller polling a dead cluster
        # would bury real faults. The access log still records each status.
        if exc.status_code in (502, 503, 504):
            logger.warning(
                "Unavailable %s on %s %s: %s",
                reference, method, request.url.path, full,
            )
        else:
            logger.error(
                "Server fault %s on %s %s: %s",
                reference, method, request.url.path, full,
                # A route that caught the error logged it; one no route caught is told only here.
                exc_info=exc.__cause__ if getattr(exc, "uncaught", False) else None,
            )

        # important: a 500 is an unexpected fault whose text is a driver or database exception,
        # so it is replaced outright. A 502/503/504/507 is an answer this application wrote ("cluster
        # X recently unreachable: certificate not trusted") that an operator needs, so it keeps
        # its message with URLs and paths stripped, and the allowlisted structured codes keep
        # their shape (`public_server_detail`).
        detail = public_server_detail(exc.status_code, exc.detail, reference)

        response = JSONResponse(
            status_code=exc.status_code,
            content={"detail": detail, "reference": reference},
            headers=getattr(exc, "headers", None),
        )
        return apply_security_headers(response)

    async def unhandled_dependency_error(request: Request, exc: Exception):
        """A cluster, pool, Vault or database failure no route caught, answered like one a route wrapped."""
        fault = StarletteHTTPException(status_code=500, detail=GENERIC_SERVER_ERROR)
        fault.__cause__ = exc
        fault.uncaught = True
        return await sanitized_http_exception_handler(request, fault)

    for kind in (
        BlockingTimeout, BlockingPoolFull, VaultClientError, LXDCertManagerError,
        requests.exceptions.ConnectionError, requests.exceptions.Timeout, *REFUSAL_KINDS,
    ):
        app.add_exception_handler(kind, unhandled_dependency_error)

    @app.exception_handler(ClientDisconnect)
    async def client_left_handler(request: Request, exc: ClientDisconnect) -> Response:
        """The caller left while its body was being read. Nobody is there to read an answer."""
        return Response(status_code=499)

    @app.exception_handler(LXDLocalStorageError)
    async def lxd_local_storage_error_handler(
        request: Request,
        exc: LXDLocalStorageError
    ):
        """Handle a backend-side failure to write LXD TLS material.

        Kept apart from the connection handler below: this is the backend's own disk, and
        reporting it as a connection error would show every healthy cluster as offline.
        """
        logger.error(f"LXD local storage error: {exc}")
        return JSONResponse(
            status_code=503,
            content={
                "error": "Backend Storage Unavailable",
                "detail": sanitize_error(exc),
                "code": "BACKEND_TEMP_STORAGE_FULL",
            },
        )

    @app.exception_handler(LXDConnectionError)
    async def lxd_connection_error_handler(
        request: Request, 
        exc: LXDConnectionError
    ):
        """Handle LXD connection errors."""
        logger.error(f"LXD connection error: {exc}")
        return JSONResponse(
            status_code=503,
            content={
                "error": "LXD Connection Error",
                "detail": cluster_error_text(exc),
                "code": "LXD_CONNECTION_ERROR",
            },
        )
    
    return app


# Create application instance
app = create_app()


if __name__ == "__main__":
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=4050,
        reload=settings.debug,
        log_level="info",
    )
