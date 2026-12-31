"""Typed backend settings, loaded from environment variables."""

import os

from pydantic_settings import BaseSettings
from pydantic import Field
from typing import Optional
from functools import lru_cache


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    # Version Management (Centralized)
    app_version: str = Field(
        default="",
        alias="APP_VERSION",
        description="Application version - propagates to all components"
    )
    # APP_VERSION is a mutable env string; the build commit and date are stamped into the image,
    # so they tell which build a running container is.
    build_date: str = Field(
        default="",
        alias="BUILD_DATE",
        description="Build timestamp, stamped at image build time"
    )
    build_commit: str = Field(
        default="",
        alias="BUILD_COMMIT",
        description="Git commit the image was built from"
    )
    # Compose passes API_VERSION through and .env.example documents it as the version the API
    # reports. Declared here so `extra = "ignore"` does not drop it.
    api_version: str = Field(
        default="",
        alias="API_VERSION",
        description="Version string the API reports for itself"
    )
    
    # API Settings
    api_title: str = "Orcastra CMP API"
    api_prefix: str = "/api/v1"
    debug: bool = Field(default=False, alias="DEBUG")
    
    # CORS Settings
    cors_origins: str = Field(
        default="",
        alias="CORS_ORIGINS",
        description="Comma-separated list of allowed origins for CORS (REQUIRED in production)"
    )
    
    # Security Settings
    rate_limit_enabled: bool = Field(
        default=True,
        alias="RATE_LIMIT_ENABLED"
    )
    rate_limit_requests: int = Field(
        default=500,
        alias="RATE_LIMIT_REQUESTS",
        description="Number of requests allowed per minute per client"
    )
    rate_limit_subnet_requests: int = Field(
        default=1500,
        alias="RATE_LIMIT_SUBNET_REQUESTS",
        description="Number of requests allowed per minute per IPv4 /24 or IPv6 /64 subnet"
    )
    rate_limit_fresh_requests: int = Field(
        default=12,
        alias="RATE_LIMIT_FRESH_REQUESTS",
        description=(
            "Requests per window per authenticated subject that may force a cache bypass "
            "(?fresh=true). Far lower than the general limit because each one triggers a "
            "real fan-out to every cluster in scope instead of a cache read."
        )
    )
    lxd_pin_server_certificate: bool = Field(
        default=True,
        alias="LXD_PIN_SERVER_CERTIFICATE",
        description=(
            "Remember each cluster's server certificate on first connection and refuse a "
            "connection that later presents a different one. LXD has no certificate authority, "
            "so this is its actual trust model rather than an extra: without it there is no "
            "server authentication at all and anyone on the path can take the mTLS session. "
            "Set false only to unblock an enrolment problem, and re-enable it."
        )
    )
    rate_limit_api_key_requests: int = Field(
        default=300,
        alias="RATE_LIMIT_API_KEY_REQUESTS",
        description=(
            "Requests per window per external API key. External integrations share one egress "
            "IP, so without this a single chatty key spends the whole per-IP budget and "
            "throttles every other integration behind that address. "
            "important: this only isolates keys while it is BELOW rate_limit_requests. At or "
            "above it the IP bucket is always reached first and the per-key one never binds, "
            "which is no isolation at all. At 300 against the default 500, one runaway key is "
            "cut at 300 and a second integration behind the same IP still has 200 left. "
            "A chunked upload client (tus PATCH per chunk) counts against this, so a client "
            "using very small chunks on a multi-GB image may need it raised; the symptom is 429 "
            "on PATCH. 0 disables the per-key bucket."
        )
    )
    rate_limit_window_seconds: int = Field(
        default=60,
        alias="RATE_LIMIT_WINDOW_SECONDS",
        description="Sliding rate limit window size in seconds"
    )
    ws_upgrade_rate_limit: int = Field(
        default=300,
        ge=0,
        alias="WS_UPGRADE_RATE_LIMIT",
        description=(
            "Terminal and console WebSocket upgrades allowed per client IP per "
            "RATE_LIMIT_WINDOW_SECONDS, deployment-wide (each worker enforces its share). Over it an "
            "upgrade is refused with 429 before it is accepted. 0 disables it; RATE_LIMIT_ENABLED=false "
            "disables it too"
        ),
    )
    security_probe_block_enabled: bool = Field(
        default=True,
        alias="SECURITY_PROBE_BLOCK_ENABLED",
        description="Block traversal, sensitive-file, and framework scanner probes before routing"
    )
    identity_binding_enabled: bool = Field(
        default=True,
        alias="IDENTITY_BINDING_ENABLED",
        description=(
            "Refuse a token whose email is bound to another account at its issuer "
            "(services/identity_binding.py). Off only for an emergency; reset bindings instead"
        ),
    )
    frontend_proxy_hosts: str = Field(
        default="frontend",
        alias="FRONTEND_PROXY_HOSTS",
        description=(
            "Comma-separated names or addresses of this deployment's frontend proxy. Only these send "
            "the client address and session mark the frontend sets; another trusted proxy passing "
            "a copy is ignored. If none resolves, every trusted proxy is believed, with a warning"
        ),
    )
    trusted_proxy_cidrs: str = Field(
        default="127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,::1/128,fc00::/7,fe80::/10",
        alias="TRUSTED_PROXY_CIDRS",
        description=(
            "Comma-separated proxy CIDRs allowed to supply client IP headers. A set value replaces "
            "this default; loopback is always trusted"
        ),
    )
    allow_private_forwarded_ips: bool = Field(
        default=False,
        alias="ALLOW_PRIVATE_FORWARDED_IPS",
        description="Allow private/reserved IPs from trusted client IP headers. Keep false for public Cloudflare deployments."
    )
    
    # Domain Configuration
    orcastra_domain: str = Field(
        default="orcastra.io",
        alias="ORCASTRA_DOMAIN",
        description="Base domain for PKI certificate common names (ex; orcastra.io)"
    )
    
    # Read-Only Mode
    read_only_mode: bool = Field(
        default=False,
        alias="READ_ONLY_MODE",
        description="When True, disable all create, update, delete operations"
    )

    # Break-glass (least-privilege admin access to tenant console/terminal)
    break_glass_default_minutes: int = Field(
        default=60,
        alias="BREAK_GLASS_DEFAULT_MINUTES",
        description="Default lifetime of a break-glass grant when the requester omits a duration"
    )
    break_glass_max_minutes: int = Field(
        default=240,
        alias="BREAK_GLASS_MAX_MINUTES",
        description="Hard cap on a break-glass grant lifetime (minutes)"
    )

    # Per-project tenant permission enforcement on power, console, metrics, tags and rebuild.
    #
    # important: on by default; a deployment that forgets the variable must get the safe case. The
    # flag gates the routes that act. Listings, the single-instance read and the project list
    # narrow by the ACL regardless, but with the flag off a tenant who cannot see an instance can
    # still stop it if they hold any policy on its cluster. Turning it off takes an explicit
    # TENANT_PERM_ENFORCEMENT_ENABLED=false.
    #
    # Flipping either way requires a container restart, because settings are lru_cache'd.
    tenant_perm_enforcement_enabled: bool = Field(
        default=True,
        alias="TENANT_PERM_ENFORCEMENT_ENABLED",
        description="Enforce per-project tenant ACL (operate/console) on power and console routes, not just cluster access."
    )

    # The paid term on a tenant access policy (core/tenant_term.py): past term_ended_at a
    # policy grants viewing only, past access_ends_at nothing. A wrong date from the integration
    # that sent it locks a paying buyer out at once, so this is the switch that stops enforcing
    # the dates (they are still stored and shown). Restart required, as above.
    tenant_term_enforcement_enabled: bool = Field(
        default=True,
        alias="TENANT_TERM_ENFORCEMENT_ENABLED",
        description="Enforce the term dates OrcaHub records on a tenant access policy.",
    )
    # How often one worker looks for access rules that name a project or instance which is gone
    # (services/tenant_rule_audit.py). Report only. 0 turns the loop off.
    tenant_rule_audit_interval_seconds: int = Field(
        default=900,
        ge=0,
        alias="TENANT_RULE_AUDIT_INTERVAL_SECONDS",
        description="Seconds between orphan access rule audits; 0 disables.",
    )

    # Tenant snapshot rights, gated separately from the flag above.
    # Policies OrcaHub pushes can already carry the "snapshot" permission, and enforcing it under
    # the flag above would switch every such grant on at deploy time for real tenants. This flag
    # keeps that a deliberate act. Partner and Admin are unaffected by it.
    snapshot_tenant_enforcement_enabled: bool = Field(
        default=False,
        alias="SNAPSHOT_TENANT_ENFORCEMENT_ENABLED",
        description="Honour the per-project tenant 'snapshot' permission. Off means only Partner and Admin may act on snapshots."
    )

    # Tenant rebuild limits (services/rebuild_admission.py). A rebuild pulls an image and rewrites a
    # whole root disk, so a Tenant gets a rolling budget per instance and a cap on rebuilds running
    # at once across its organization's projects on one cluster. Either at 0 turns tenant rebuild
    # off. Partner and Admin are held only to one rebuild in flight per instance.
    tenant_rebuild_per_instance_per_hour: int = Field(
        default=3,
        ge=0,
        le=100,
        alias="TENANT_REBUILD_PER_INSTANCE_PER_HOUR",
        description="Rebuilds a Tenant may start per instance in a rolling hour. 0 turns tenant rebuild off.",
    )
    tenant_rebuild_concurrent_per_org: int = Field(
        default=2,
        ge=0,
        le=100,
        alias="TENANT_REBUILD_CONCURRENT_PER_ORG",
        description="Tenant rebuilds that may run at once across one organization's projects on a cluster. 0 turns tenant rebuild off.",
    )

    instance_files_enabled: bool = Field(
        default=True,
        alias="INSTANCE_FILES_ENABLED",
        description="Offer the file explorer. Off, its routes answer 503 feature_disabled.",
    )
    # The credentials panel (passwords, users, SSH keys inside a guest). Off, its routes answer
    # 503 feature_disabled and the console hides the tab.
    guest_credentials_enabled: bool = Field(
        default=True,
        alias="GUEST_CREDENTIALS_ENABLED",
        description="Offer the guest credentials panel. Off, its routes answer 503 feature_disabled.",
    )
    instance_files_max_transfer_bytes: int = Field(
        default=20_000_000_000,
        alias="INSTANCE_FILES_MAX_TRANSFER_BYTES",
        description="Largest single file or folder archive moved through the file explorer.",
    )
    # Orcastra's own recurring snapshots, a mechanism separate from LXD's native snapshot
    # schedule, which they never write.
    #
    # important: off by default. A scheduler that starts taking snapshots on live customer
    # clusters as a side effect of a deploy is not a deliberate act. The flag gates the loop and
    # the routes, so a deployment that has not turned it on has no surface at all.
    snapshot_schedules_enabled: bool = Field(
        default=False,
        alias="SNAPSHOT_SCHEDULES_ENABLED",
        description="Enable operator-owned recurring snapshot schedules, and the loop that runs them."
    )
    snapshot_schedule_tick_seconds: int = Field(
        default=30,
        alias="SNAPSHOT_SCHEDULE_TICK_SECONDS",
        description="How often each worker looks for a schedule that has come due."
    )
    snapshot_schedule_batch: int = Field(
        default=8,
        alias="SNAPSHOT_SCHEDULE_BATCH",
        description="How many due schedules one worker claims per tick."
    )

    # Removing the LXD trust entries of client certificates the dashboard replaced.
    #
    # On by default, unlike the snapshot schedule loop, because what it deletes is narrow: only a
    # fingerprint this dashboard recorded superseding on that cluster, only once the cluster has
    # been shown to trust the current certificate, and only after the grace period. The flag gates
    # the timed sweep alone. Recording, "Remove now" and removal at deregistration always work.
    lxd_trust_cleanup_enabled: bool = Field(
        default=True,
        alias="LXD_TRUST_CLEANUP_ENABLED",
        description="Remove superseded dashboard certificates from LXD trust once the grace period ends."
    )
    lxd_trust_cleanup_grace_seconds: int = Field(
        default=600,
        ge=60,
        alias="LXD_TRUST_CLEANUP_GRACE_SECONDS",
        description="How long a superseded certificate stays trusted after the current one is proven."
    )
    lxd_trust_cleanup_tick_seconds: int = Field(
        default=60,
        ge=10,
        alias="LXD_TRUST_CLEANUP_TICK_SECONDS",
        description="How often each worker looks for superseded trust entries that are due."
    )

    # Durable instance and project migration. This gates only new plan/job admission. Recovery,
    # audit delivery, retention, and authorized actions stay available for already durable jobs.
    # The instance-level stages are on by default and each flag remains a kill switch.
    migration_center_enabled: bool = Field(
        default=True,
        alias="MIGRATION_CENTER_ENABLED",
        description="Enable new Migration Center plan creation and job execution.",
    )
    project_relocation_enabled: bool = Field(
        default=True,
        alias="PROJECT_RELOCATION_ENABLED",
        description="Master gate for every project-scope relocation stage.",
    )
    migration_durable_copy_enabled: bool = Field(
        default=True,
        alias="MIGRATION_DURABLE_COPY_ENABLED",
        description="Enable durable copy execution after read-only preflight is validated.",
    )
    migration_instance_move_enabled: bool = Field(
        default=True,
        alias="MIGRATION_INSTANCE_MOVE_ENABLED",
        description="Enable staged instance move execution after durable copy is validated.",
    )
    migration_project_member_relocation_enabled: bool = Field(
        default=True,
        alias="MIGRATION_PROJECT_MEMBER_RELOCATION_ENABLED",
        description="Enable whole-project workload relocation between members of one cluster.",
    )
    migration_project_cross_cluster_enabled: bool = Field(
        default=True,
        alias="MIGRATION_PROJECT_CROSS_CLUSTER_ENABLED",
        description=(
            "Enable whole-project staged relocation: to another cluster, or under a new name on "
            "the same cluster."
        ),
    )
    migration_plan_ttl_seconds: int = Field(
        default=900,
        ge=60,
        le=3600,
        alias="MIGRATION_PLAN_TTL_SECONDS",
        description="Seconds before a migration draft requires a fresh preflight.",
    )
    migration_default_retention_hours: int = Field(
        default=24,
        ge=1,
        le=168,
        alias="MIGRATION_DEFAULT_RETENTION_HOURS",
        description="Default rollback window while a fenced source is retained.",
    )
    migration_max_retention_hours: int = Field(
        default=168,
        ge=1,
        le=168,
        alias="MIGRATION_MAX_RETENTION_HOURS",
        description="Maximum source-retention window accepted by the migration API.",
    )
    migration_recovery_tick_seconds: int = Field(
        default=15,
        ge=1,
        le=300,
        alias="MIGRATION_RECOVERY_TICK_SECONDS",
        description="How often a worker searches for recoverable migration jobs.",
    )
    migration_global_concurrency: int = Field(
        default=2,
        ge=1,
        le=16,
        alias="MIGRATION_GLOBAL_CONCURRENCY",
        description="Maximum migrations this deployment may drive concurrently.",
    )
    migration_approved_builds: str = Field(
        default="",
        alias="MIGRATION_APPROVED_BUILDS",
        description="Deprecated alias of MIGRATION_BUILD_ALLOW, kept for existing deployments.",
    )
    key_image_servers_allow: str = Field(
        default="",
        alias="KEY_IMAGE_SERVERS_ALLOW",
        description=(
            "Comma-separated https hosts an API key may name as an image server, in addition to the "
            "public catalogues, ORCA's appliance stream (images.orca.id) and the registered clusters "
            "(core/key_pull_sources.py), ex; an "
            "integrator's own simplestreams mirror."
        ),
    )
    migration_build_allow: str = Field(
        default="",
        alias="MIGRATION_BUILD_ALLOW",
        description=(
            "Comma-separated exact engine:server_version builds admitted in addition to the "
            "built-in minimum patched LXD and Incus policies (core/engine_baseline.py)."
        ),
    )
    migration_build_deny: str = Field(
        default="",
        alias="MIGRATION_BUILD_DENY",
        description="Comma-separated exact engine:server_version builds refused even when allowed.",
    )
    migration_recovery_actions_enabled: bool = Field(
        default=True,
        alias="MIGRATION_RECOVERY_ACTIONS_ENABLED",
        description="Allow rollback and source cleanup (finalize) of a retained move.",
    )
    migration_auto_cleanup_enabled: bool = Field(
        default=True,
        alias="MIGRATION_AUTO_CLEANUP_ENABLED",
        description="Delete a retained move source automatically once its retention expires.",
    )
    migration_running_source_enabled: bool = Field(
        default=True,
        alias="MIGRATION_RUNNING_SOURCE_ENABLED",
        description="Stop a running source for a cold transfer and start the target afterwards.",
    )
    migration_default_stop_timeout_seconds: int = Field(
        default=120,
        ge=10,
        le=900,
        alias="MIGRATION_DEFAULT_STOP_TIMEOUT_SECONDS",
        description="Graceful stop budget for a running source before the transfer.",
    )
    migration_project_max_instances: int = Field(
        default=25,
        ge=1,
        le=200,
        alias="MIGRATION_PROJECT_MAX_INSTANCES",
        description="Most instances one project relocation moves. Larger projects move in parts.",
    )
    migration_orcahub_identity_change_enabled: bool = Field(
        default=False,
        alias="MIGRATION_ORCAHUB_IDENTITY_CHANGE_ENABLED",
        description=(
            "Allow moving workloads of OrcaHub-provisioned projects to another project or "
            "cluster. Off until OrcaHub accepts a relocation event."
        ),
    )
    migration_lxd_native_cross_project_move_approved_builds: str = Field(
        default="",
        alias="MIGRATION_LXD_NATIVE_CROSS_PROJECT_MOVE_APPROVED_BUILDS",
        description=(
            "Comma-separated exact lxd:server_version values independently approved for the "
            "native cross-project move path after GHSA-5g5r-wh97-qcq2 review."
        ),
    )

    # ── Task journal (the bottom panel's Tasks, Queue and Cluster Log) ─────────────────────────
    # On by default: it only reads the clusters and writes the dashboard's own database. One flag
    # gates the follower, the activity sink, the prune loop and the routes together, so a
    # deployment that has turned it off has no surface at all rather than one that answers but
    # never fills.
    task_journal_enabled: bool = Field(
        default=True,
        alias="TASK_JOURNAL_ENABLED",
        description="Journal LXD operations and dashboard activity into Postgres and serve the task panel."
    )
    # important: at least one day. Zero or a negative value would make the first prune pass
    # delete every row, so a bad value refuses to boot instead.
    task_journal_retention_days: int = Field(
        default=30,
        ge=1,
        alias="TASK_JOURNAL_RETENTION_DAYS",
        description="Days a task row is kept before the prune loop removes it (at least 1)."
    )
    cluster_log_retention_days: int = Field(
        default=30,
        ge=1,
        alias="CLUSTER_LOG_RETENTION_DAYS",
        description="Days a cluster log line is kept before the prune loop removes it (at least 1)."
    )
    # A My Keys audit row is a credential's trail (create, download, delete), kept a year by
    # default, never less than the cluster log above (task_journal/repository_sweeps.prune_batch).
    my_keys_audit_retention_days: int = Field(
        default=365,
        ge=1,
        alias="MY_KEYS_AUDIT_RETENTION_DAYS",
        description="Days to keep My Keys audit rows in cluster_log.",
    )
    # A sign-in row holds the address and browser an account signed in from (personal data), so it
    # has its own retention, independent of the task journal being on.
    account_sign_in_retention_days: int = Field(
        default=365,
        ge=1,
        alias="ACCOUNT_SIGN_IN_RETENTION_DAYS",
        description="Days a sign-in is kept in an account's sign-in history (at least 1).",
    )
    task_journal_follower_retry_seconds: int = Field(
        default=15,
        ge=1,
        alias="TASK_JOURNAL_FOLLOWER_RETRY_SECONDS",
        description="How often a worker that does not hold the follower lock tries to take it."
    )
    # important: a cluster registered read-only for inspection must not have its operations copied
    # into this database, and must never become a cancel target. Names here are never subscribed,
    # seeded or listed, by the journal or by the cache clearance below.
    task_journal_exclude_clusters: str = Field(
        default="",
        alias="TASK_JOURNAL_EXCLUDE_CLUSTERS",
        description="Comma-separated cluster ids the task journal never follows."
    )
    # A change made on the cluster itself (the lxc CLI, the LXD UI) passes no route; without this
    # the console's cached lists show the earlier state for their TTL. Runs on the elected follower
    # only, so it needs task_journal_enabled as well.
    task_journal_cache_clearance: bool = Field(
        default=True,
        alias="TASK_JOURNAL_CACHE_CLEARANCE",
        description="Clear cached lists when a cluster's event stream reports a change made outside the console."
    )

    # An API key grant reaches only the registration of a cluster id it was given for
    # (services/cluster_generations.py). A kill switch: off, a grant matches by id alone, and a key
    # still naming a deregistered id reaches whatever is registered under it next.
    key_grant_generations: bool = Field(
        default=True,
        alias="KEY_GRANT_GENERATIONS",
        description="Bind API key grants to the cluster registration they were given for."
    )

    # ── MCP (Model Context Protocol) server ────────────────────────────────────────────────────
    # On, with an off switch for an operator who wants one.
    #
    # important: these flags decide what is offered; none of them, nor MCP_GUEST_TOOLS_ENABLED
    # below the extensions block, is the security boundary. The endpoint requires a valid
    # integration API key and narrows `tools/list` per key. The boundary is the capability (explicit,
    # never inherited by a legacy key), the per-cluster grant, the project allow-list and, for the
    # desktop family, the owning organization's consent row. A change needs a restart.
    mcp_enabled: bool = Field(
        default=True,
        alias="MCP_ENABLED",
        description="Serve the MCP endpoint at {api_prefix}/mcp, authenticated by integration API keys."
    )
    mcp_allowed_hosts: str = Field(
        default="",
        alias="MCP_ALLOWED_HOSTS",
        description="Comma-separated Host values the MCP endpoint accepts (DNS-rebinding protection). Empty disables the check, which is correct behind a proxy that already pins Host."
    )
    mcp_admin_tools_enabled: bool = Field(
        default=True,
        alias="MCP_ADMIN_TOOLS_ENABLED",
        description="Offer the destructive tools (delete instance and snapshot, create and delete networks, storage pools and projects). A key's grant decides whether they run AND whether they are listed, so this is an operator's off switch rather than the boundary."
    )
    mcp_desktop_tools_enabled: bool = Field(
        default=True,
        alias="MCP_DESKTOP_TOOLS_ENABLED",
        description="Offer the tools that see and drive a guest's graphical session. Each costs a capability of its own that no application type seeds and no legacy key inherits, and the organization owning the cluster must separately have consented in desktop_control_policy."
    )
    # ── Extensions (add-ons) ──────────────────────────────────────────────────────────────────
    # Settings are lru_cache'd, so every one of these needs a restart to take effect.
    extensions_enabled: bool = Field(
        default=True,
        alias="EXTENSIONS_ENABLED",
        description="Serve the add-on registry, installation and settings endpoints."
    )
    extension_max_installs_per_org: int = Field(
        default=25,
        alias="EXTENSION_MAX_INSTALLS_PER_ORG",
        description="Cap on live installations in one organization. 0 disables the cap."
    )
    extension_reconcile_interval_seconds: int = Field(
        default=300,
        alias="EXTENSION_RECONCILE_INTERVAL_SECONDS",
        description="How often the sweep reclaims orphaned credentials and narrows drifted scope. This is the window in which a partner losing a cluster is still reachable by an installation under it, and it is documented as such rather than left implicit."
    )
    extension_credential_expire_days: int = Field(
        default=365,
        alias="EXTENSION_CREDENTIAL_EXPIRE_DAYS",
        description="Lifetime of an installation credential. expiry_state already warns at 14 days, so this doubles as a renewal signal with no extra machinery."
    )
    extension_credential_min_rotate_seconds: int = Field(
        default=60,
        alias="EXTENSION_CREDENTIAL_MIN_ROTATE_SECONDS",
        description="Floor between two rotations of the same installation, so a loop cannot mint unbounded Vault keys."
    )
    public_openapi_enabled: bool = Field(
        default=True,
        alias="PUBLIC_OPENAPI_ENABLED",
        description="Serve the curated add-on API document. Unauthenticated on purpose: an integrator needs the specification before they hold a credential, and it names no internal route. The full internal document stays off in production regardless."
    )
    public_docs_ui_enabled: bool = Field(
        default=True,
        alias="PUBLIC_DOCS_UI_ENABLED",
        description="Render the add-on API document in a browser. Requires PUBLIC_OPENAPI_ENABLED."
    )
    webhook_dest_allowlist_cidrs: str = Field(
        default="",
        alias="WEBHOOK_DEST_ALLOWLIST_CIDRS",
        description="Comma-separated CIDRs a webhook may be delivered to even though they are private. IGNORED unless DEBUG is true, because every address on a deployment host is private and a test receiver has to live somewhere. Setting this in production has no effect."
    )
    webhook_allow_http: bool = Field(
        default=False,
        alias="WEBHOOK_ALLOW_HTTP",
        description="Accept a plain-http delivery endpoint. IGNORED unless DEBUG is true, for the same reason: a local receiver has no certificate this deployment would trust."
    )
    public_api_base_url: str = Field(
        default="",
        alias="PUBLIC_API_BASE_URL",
        description="Absolute base URL integrators reach this deployment on, for example https://api.example.com. Used as the `servers` entry of the public API document and as the `source` of a webhook envelope. A relative servers entry makes a generated client unusable, so this is required when DEBUG is false."
    )
    public_dashboard_url: str = Field(
        default="",
        alias="PUBLIC_DASHBOARD_URL",
        description="Absolute base URL people open the dashboard on, for example https://app.example.com. The console links an integration key mints (POST /integrations/console-tickets) point here; without it they are refused with 503. The compose files default it to NEXTAUTH_URL."
    )
    integration_console_launch_ttl_seconds: int = Field(
        default=60,
        ge=10,
        le=300,
        alias="INTEGRATION_CONSOLE_LAUNCH_TTL_SECONDS",
        description="How long a console link from POST /integrations/console-tickets can be opened. It opens once."
    )
    integration_console_session_max_minutes: int = Field(
        default=240,
        ge=5,
        le=1440,
        alias="INTEGRATION_CONSOLE_SESSION_MAX_MINUTES",
        description="Longest a console or terminal opened from an integration link stays open. A request may ask for less, never more."
    )
    integration_credentials_reads_per_key_per_minute: int = Field(
        default=60,
        ge=1,
        le=600,
        alias="INTEGRATION_CREDENTIALS_READS_PER_KEY_PER_MINUTE",
        description="Reads of app credentials (POST /integrations/instance-credentials) one integration key may make per minute, across all instances."
    )
    integration_credentials_reads_per_instance_per_minute: int = Field(
        default=12,
        ge=1,
        le=120,
        alias="INTEGRATION_CREDENTIALS_READS_PER_INSTANCE_PER_MINUTE",
        description="Reads of app credentials one integration key may make per minute for one instance. Enough to poll every five seconds."
    )
    image_export_max_active_per_worker: int = Field(
        default=1,
        ge=1,
        le=8,
        alias="IMAGE_EXPORT_MAX_ACTIVE_PER_WORKER",
        description="Image exports (GET /integrations/image-exports) one worker streams at once. Each holds a cluster connection and a thread for as long as the image takes to download; beyond it the request answers 503 busy."
    )
    image_export_max_active_per_key: int = Field(
        default=1,
        ge=1,
        le=8,
        alias="IMAGE_EXPORT_MAX_ACTIVE_PER_KEY",
        description="Image exports one integration key streams at once, across every worker. Beyond it the request answers 429 key_busy, so one key cannot hold every worker's slot."
    )
    image_export_send_timeout_seconds: int = Field(
        default=120,
        ge=10,
        le=3600,
        alias="IMAGE_EXPORT_SEND_TIMEOUT_SECONDS",
        description="Longest the caller may take to accept one 1 MiB chunk of an export before it is abandoned. Keeps a stalled or trickling reader from holding a slot."
    )
    image_export_starts_per_key_per_hour: int = Field(
        default=60,
        ge=1,
        le=600,
        alias="IMAGE_EXPORT_STARTS_PER_KEY_PER_HOUR",
        description="Image exports one integration key may start per hour, across every cluster. A retry counts as a start."
    )
    image_export_max_bytes: int = Field(
        default=200 * 1024 * 1024 * 1024,
        ge=1024 * 1024,
        alias="IMAGE_EXPORT_MAX_BYTES",
        description="Largest image (as LXD stores it) an export may stream. A larger one answers 413."
    )
    image_export_read_timeout_seconds: int = Field(
        default=300,
        ge=10,
        le=3600,
        alias="IMAGE_EXPORT_READ_TIMEOUT_SECONDS",
        description="Longest silence from the cluster while an export streams before it is abandoned."
    )
    extension_credential_max_grace_seconds: int = Field(
        default=86400,
        alias="EXTENSION_CREDENTIAL_MAX_GRACE_SECONDS",
        description="Longest overlap a rotation may leave the superseded credential alive for."
    )

    mcp_guest_tools_enabled: bool = Field(
        default=True,
        alias="MCP_GUEST_TOOLS_ENABLED",
        description="Offer the tools that reach inside a guest (exec, read and write files). They run as root unless a user is named and cost a capability no application type seeds."
    )

    # Offboarding: remove OrganizationMember rows for orgs in a sync push whose email is missing
    # from OrcaHub's pushed roster (OrcaHub is the source of truth and never sends an explicit
    # member-remove). Off by default because it is destructive: it revokes org-scope access and
    # cascades tenant policy assignments. Turn it on only once OrcaHub sends a complete roster per
    # pushed org. Flipping requires a container restart (settings are lru_cache'd).
    member_reconcile_enabled: bool = Field(
        default=False,
        alias="MEMBER_RECONCILE_ENABLED",
        description="Remove members no longer in OrcaHub's pushed roster (per synced org). Destructive; default off."
    )

    # Several integration keys may own one synced organization (app/services/organization_owners.py).
    # Off: the owner-key routes answer 404, validate reports no feature and refusals offer no co-owner,
    # so integrations see the single-owner behaviour. The owner set itself exists either way.
    integration_multi_owner_enabled: bool = Field(
        default=False,
        alias="INTEGRATION_MULTI_OWNER_ENABLED",
        description="Let more than one integration key own a synced organization (enrollment, owner-key routes).",
    )

    # Observe-only mode for the member reconcile, on by default: the first time reconcile is enabled
    # it only logs the members it would remove, so operators can audit a few real syncs before
    # turning this off to enforce removals. Requires a container restart to flip.
    member_reconcile_dry_run: bool = Field(
        default=True,
        alias="MEMBER_RECONCILE_DRY_RUN",
        description="When member reconcile is enabled, only log intended removals instead of deleting. Default on (observe-only)."
    )

    # Authentication / Authentik OIDC Configuration
    auth_enabled: bool = Field(
        default=True,
        alias="AUTH_ENABLED",
        description="Enable JWT authentication. Disable only for local development."
    )
    authentik_issuer: str = Field(
        default="",
        alias="AUTHENTIK_ISSUER",
        description="Authentik OIDC issuer URL (ex; https://auth.example.com/application/o/app/)"
    )
    authentik_audience: str = Field(
        default="",
        alias="AUTHENTIK_AUDIENCE",
        description="Expected JWT audience (typically the Authentik client ID)"
    )
    auth_jwks_cache_ttl: int = Field(
        default=3600,
        alias="AUTH_JWKS_CACHE_TTL",
        description="JWKS cache TTL in seconds (default: 1 hour)"
    )
    auth_jwks_max_stale: int = Field(
        default=86400,
        ge=60,
        alias="AUTH_JWKS_MAX_STALE",
        description=(
            "How long, in seconds, the last successfully fetched JWKS keeps verifying tokens while "
            "the identity provider cannot be reached (default: 24 hours). Past it, signed-in "
            "requests answer 503 until a fetch succeeds. Never shorter than AUTH_JWKS_CACHE_TTL."
        ),
    )
    auth_jwt_leeway_seconds: int = Field(
        default=30,
        ge=0,
        le=120,
        alias="AUTH_JWT_LEEWAY_SECONDS",
        description=(
            "Clock skew, in seconds, allowed when checking an access token's exp and iat and a "
            "WebSocket ticket's session end (default: 30). The dashboard refreshes 120 s before "
            "expiry, so this only absorbs clocks that disagree; 0 checks to the second"
        ),
    )
    ws_query_token_enabled: bool = Field(
        default=False,
        alias="WS_QUERY_TOKEN_ENABLED",
        description=(
            "Accept an access token in a WebSocket's ?token= query again. Off: sockets open only "
            "with single-use tickets from POST /ws-tickets. On only to roll back to a frontend "
            "that predates them"
        ),
    )

    # Authentik Admin API (for pushing user group updates from Orcastra)
    authentik_api_url: str = Field(
        default="",
        alias="AUTHENTIK_API_URL",
        description="Authentik Admin API base URL (ex; https://auth.example.com/api/v3)"
    )
    authentik_api_token: str = Field(
        default="",
        alias="AUTHENTIK_API_TOKEN",
        description="Authentik Admin API token for user/group management"
    )
    
    # Vault Configuration
    vault_enabled: bool = Field(
        default=False,
        alias="VAULT_ENABLED",
        description="Enable Vault integration for certificate management"
    )
    vault_addr: str = Field(
        default="",
        alias="VAULT_ADDR",
        description="HashiCorp Vault server address (REQUIRED when VAULT_ENABLED=true)"
    )
    vault_token: Optional[str] = Field(
        default=None,
        alias="VAULT_TOKEN",
        description="Vault authentication token"
    )
    vault_cacert: str = Field(
        default="",
        alias="VAULT_CACERT",
        description=(
            "PEM bundle of the CA that signed Vault's listener certificate (core/vault_tls.py). "
            "Empty uses the system trust store; verification is never skipped"
        ),
    )
    vault_token_renew_enabled: bool = Field(
        default=True,
        alias="VAULT_TOKEN_RENEW_ENABLED",
        description=(
            "Renew VAULT_TOKEN from the backend (one worker, under a Redis lease) before it lapses. "
            "A periodic token stays valid for as long as the dashboard runs."
        ),
    )
    vault_token_renew_check_seconds: int = Field(
        default=3600,
        ge=60,
        le=86400,
        alias="VAULT_TOKEN_RENEW_CHECK_SECONDS",
        description="How often the token's lifetime is checked; a short-lived token is checked sooner.",
    )
    vault_pki_role: str = Field(
        default="lxd",
        alias="VAULT_PKI_ROLE",
        description="Vault PKI role for LXD certificate generation"
    )
    vault_clusters_path: str = Field(
        default="secret/data/clusters",
        alias="VAULT_CLUSTERS_PATH",
        description="Vault KV v2 path for cluster data"
    )
    vault_cert_ttl: str = Field(
        default="720h",
        alias="VAULT_CERT_TTL",
        description=(
            "Default lifetime of a cluster's client certificate (720h = 30 days), what registration "
            "issues when the operator keeps the default. Keep it at or under the pki_int/lxd role "
            "max_ttl (8760h = 1 year): Vault silently shortens a longer ttl to max_ttl."
        ),
    )
    cluster_cert_allow_longest: bool = Field(
        default=True,
        alias="CLUSTER_CERT_ALLOW_LONGEST",
        description=(
            "Offer a cluster certificate that lasts until the issuing CA expires. It is issued with "
            "Vault's not_after, which the role's max_ttl does not bound, so a deployment that lowered "
            "max_ttl as a policy should set this false."
        ),
    )
    vault_unseal_ui_enabled: bool = Field(
        default=True,
        alias="VAULT_UNSEAL_UI_ENABLED",
        description=(
            "Let an Administrator submit Vault unseal key shares from Host Health. The shares pass "
            "through the backend to Vault's sys/unseal and are never stored or logged. Set false to "
            "keep unsealing on the Vault host only."
        )
    )

    # Host Health: the dashboard's own dependencies (Vault, logging, IdP, Postgres, Redis, disk)
    host_health_interval_seconds: int = Field(
        default=30,
        ge=10,
        le=600,
        alias="HOST_HEALTH_INTERVAL_SECONDS",
        description="How often one worker re-checks the dashboard's dependencies"
    )
    host_health_log_stall_seconds: int = Field(
        default=180,
        ge=60,
        le=1800,
        alias="HOST_HEALTH_LOG_STALL_SECONDS",
        description="How long Fluent Bit may retry without delivering one record before logging is reported down"
    )
    fluent_bit_metrics_url: str = Field(
        default="http://fluent-bit:2020",
        alias="FLUENT_BIT_METRICS_URL",
        description="Fluent Bit HTTP server (HTTP_Server On) read for delivery metrics; empty disables the logging check"
    )

    # Release notice (services/release_check/): the public release manifest in orcastra-docs, read
    # twice a day by one worker. Nothing identifying this deployment is sent.
    release_check_enabled: bool = Field(
        default=True,
        alias="RELEASE_CHECK_ENABLED",
        description="Read the public release manifest and tell Administrators about newer or deprecated versions",
    )
    release_feed_url: str = Field(
        default="",
        alias="RELEASE_FEED_URL",
        description="A mirror of the release manifest (https); empty reads the published feed",
    )
    release_feed_private_cidrs: str = Field(
        default="",
        alias="RELEASE_FEED_PRIVATE_CIDRS",
        description="Comma-separated private networks a RELEASE_FEED_URL mirror may sit on",
    )

    # Kernel CVE status (services/kernel_cve_feed/): Ubuntu's public record of each tracked kernel
    # CVE, read by one worker every few hours. Nothing identifying this deployment is sent.
    kernel_cve_feed_enabled: bool = Field(
        default=True,
        alias="KERNEL_CVE_FEED_ENABLED",
        description="Read Ubuntu's status of each tracked kernel CVE; false keeps the built-in data only",
    )
    kernel_cve_feed_url: str = Field(
        default="",
        alias="KERNEL_CVE_FEED_URL",
        description="A mirror of Ubuntu's CVE records: an https URL with {id} where the CVE id goes; empty reads ubuntu.com",
    )
    # At most 48 so a read always lands well inside the three days a verdict trusts a record
    # (kernel_advisory.UBUNTU_GOOD_FOR), with room for the failure backoff.
    kernel_cve_feed_interval_hours: int = Field(
        default=6,
        ge=1,
        le=48,
        alias="KERNEL_CVE_FEED_INTERVAL_HOURS",
        description="How often Ubuntu's record of each tracked kernel CVE is read",
    )
    kernel_cve_feed_private_cidrs: str = Field(
        default="",
        alias="KERNEL_CVE_FEED_PRIVATE_CIDRS",
        description="Comma-separated private networks a KERNEL_CVE_FEED_URL mirror may sit on",
    )

    # Hypervisor releases (services/hypervisor_releases/): the newest LXD and Incus release on each
    # track, from the Snap Store and GitHub, read by one worker. Nothing identifying this
    # deployment or its Clusters is sent. False for an install with no route to the internet.
    hypervisor_release_check_enabled: bool = Field(
        default=True,
        alias="HYPERVISOR_RELEASE_CHECK_ENABLED",
        description="Read the public LXD and Incus release feeds and tell Partners when a Cluster's track has a newer release",
    )
    # At most 48 so a read always lands well inside the seven days a verdict trusts the
    # feed (hypervisor_releases.verdict.GOOD_FOR_SECONDS), with room for the failure backoff.
    hypervisor_release_check_interval_hours: int = Field(
        default=6,
        ge=1,
        le=48,
        alias="HYPERVISOR_RELEASE_CHECK_INTERVAL_HOURS",
        description="How often the LXD and Incus release feeds are read",
    )

    # OpenSearch Archive Configuration
    opensearch_archive_enabled: bool = Field(
        default=False,
        alias="OPENSEARCH_ARCHIVE_ENABLED",
        description="Enable OpenSearch archive management API (requires OpenSearch connectivity)"
    )
    opensearch_url: str = Field(
        default="",
        alias="OPENSEARCH_URL",
        description="OpenSearch base URL (ex; https://logging-vm:9200)"
    )
    opensearch_admin_user: str = Field(
        default="admin",
        alias="OPENSEARCH_ADMIN_USER",
        description="OpenSearch admin user for archive operations"
    )
    opensearch_admin_password: str = Field(
        default="",
        alias="OPENSEARCH_ADMIN_PASSWORD",
        description="OpenSearch admin password"
    )
    opensearch_ssl_verify: bool = Field(
        default=True,
        alias="OPENSEARCH_SSL_VERIFY",
        description=(
            "Verify SSL certs when connecting to OpenSearch. Defaults on: the admin password "
            "travels on this connection, and an unverified TLS channel carrying a credential is "
            "the shape a network attacker wants. Set it false deliberately for a self-signed "
            "development cluster rather than inheriting it."
        )
    )
    opensearch_snapshot_repo: str = Field(
        default="orcastra-archive",
        alias="OPENSEARCH_SNAPSHOT_REPO",
        description="Name of the snapshot repository in OpenSearch"
    )
    
    # Cache Configuration
    redis_enabled: bool = Field(
        default=False,
        alias="REDIS_ENABLED",
        description="Enable Redis caching for improved performance"
    )
    redis_url: str = Field(
        default="redis://redis:6379/0",
        alias="REDIS_URL",
        description="Redis connection URL (use redis:6379 for Docker, localhost:6380 for local)"
    )
    internal_service_ports: str = Field(
        default="",
        alias="ORCASTRA_INTERNAL_PORTS",
        description="Ports on this host's loopback that belong to the deployment itself, for example the "
                    "frontend's. A cluster endpoint may not point at one (core/cluster_endpoints.py)."
    )
    redis_encryption_enabled: bool = Field(
        default=True,
        alias="REDIS_ENCRYPTION_ENABLED",
        description="Enable encryption for sensitive data in Redis cache"
    )
    redis_encryption_key: Optional[str] = Field(
        default=None,
        alias="REDIS_ENCRYPTION_KEY",
        description="Base64-encoded Fernet encryption key for Redis cache. Generate with: python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'"
    )

    # One LXD console operation per graphical console: the four SPICE channels of a display meet
    # in Redis (services/spice_session.py) instead of each creating an operation of its own.
    # Off, each channel creates its own operation, which is also its fallback when the shared
    # record does not appear.
    console_shared_spice_operation: bool = Field(
        default=True,
        alias="CONSOLE_SHARED_SPICE_OPERATION",
        description="Share one LXD console operation between the SPICE channels of a display",
    )

    # Live console/terminal sessions are shared across uvicorn workers through Redis,
    # because a WebSocket pins to one worker while the REST poll that lists sessions
    # does not. These two tune that share.
    # important: keep STALE > 3 x HEARTBEAT. The stale window decides a session is gone:
    # near the heartbeat a busy worker looks dead and the list flickers; very high, a
    # killed worker's sessions stay listed as connected that long. Raise both or neither.
    session_registry_heartbeat_seconds: int = Field(
        default=2,
        alias="SESSION_REGISTRY_HEARTBEAT_SECONDS",
        description="How often each worker republishes its live sessions, in seconds"
    )
    session_registry_stale_seconds: int = Field(
        default=10,
        alias="SESSION_REGISTRY_STALE_SECONDS",
        description="Age at which a published session is treated as gone (must exceed 3x the heartbeat)"
    )
    secret_key: str = Field(
        default="",
        alias="SECRET_KEY",
        description="Secret key for general encryption (REQUIRED - generate with: openssl rand -hex 32)"
    )
    cache_ttl_vault_metadata: int = Field(
        default=600,
        alias="CACHE_TTL_VAULT_METADATA",
        description="Cache TTL for Vault metadata in seconds (default: 10 minutes)"
    )
    # No TTL for Vault certificates: certificates are never cached in Redis.
    cache_ttl_lxd_data: int = Field(
        default=60,
        alias="CACHE_TTL_LXD_DATA",
        description="Cache TTL for LXD data (instances, projects, etc) in seconds (default: 1 minute)"
    )
    
    # Vault path for encryption key (stored in Vault, not env var)
    vault_encryption_key_path: str = Field(
        default="secret/data/orcastra/encryption-key",
        alias="VAULT_ENCRYPTION_KEY_PATH",
        description="Vault path to fetch encryption key from. Key should be stored as {data: {key: '<fernet-key>'}}"
    )
    
    def get_cors_origins(self) -> list[str]:
        """Parse CORS origins from comma-separated string."""
        if self.cors_origins == "*":
            return ["*"]
        return [origin.strip() for origin in self.cors_origins.split(",")]
    
    class Config:
        env_file = ".env"
        extra = "ignore"


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance."""
    return Settings()


def configured_worker_count() -> int:
    """The uvicorn worker count this process was started among (WEB_CONCURRENCY, default 1).

    Read from the environment, not Settings: uvicorn takes its --workers default from the
    same variable (backend/Dockerfile), and this has to agree with what uvicorn did.
    """
    try:
        return max(1, int(os.environ.get("WEB_CONCURRENCY", "1")))
    except ValueError:
        return 1


def release_feed_exemptions() -> tuple:
    """Private networks the release feed may be read from: only for an operator's own mirror.

    The published feed is public, so with no RELEASE_FEED_URL nothing is exempt. The URL comes from
    the deployment's environment, never from a request, which is why a mirror on a private network
    is allowed in production at all.
    """
    settings = get_settings()
    return _mirror_exemptions(settings.release_feed_url, settings.release_feed_private_cidrs)


def kernel_cve_feed_exemptions() -> tuple:
    """Private networks Ubuntu's CVE records may be read from: only for an operator's own mirror
    (KERNEL_CVE_FEED_URL), for the reason release_feed_exemptions gives."""
    settings = get_settings()
    return _mirror_exemptions(settings.kernel_cve_feed_url, settings.kernel_cve_feed_private_cidrs)


def _mirror_exemptions(url: str, cidrs: str) -> tuple:
    """Private networks a configured mirror may sit on, never loopback, link-local or everything.

    important: the fetch checks the address and then lets httpx resolve the name again, so an
    exemption that covers loopback or the cloud metadata range would let a mirror name whose DNS
    changes between the two lookups reach them.
    """
    import ipaddress
    import logging

    if not (url or "").strip():
        return ()
    never = tuple(
        ipaddress.ip_network(cidr)
        for cidr in ("0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "::/128", "::1/128", "fe80::/10")
    )
    networks = []
    for raw in (cidrs or "").split(","):
        try:
            network = ipaddress.ip_network(raw.strip(), strict=False)
        except ValueError:
            continue
        if network.prefixlen == 0 or any(
            network.version == bad.version and network.overlaps(bad) for bad in never
        ):
            logging.getLogger(__name__).warning("Ignoring mirror exemption %s: it covers a reserved range", network)
            continue
        networks.append(network)
    return tuple(networks)


def webhook_destination_exemptions() -> tuple:
    """CIDRs a webhook delivery may reach despite being private, or nothing.

    important: gated on DEBUG here, so a value copied from a development compose file into a
    production one is read and discarded.
    """
    import ipaddress

    settings = get_settings()
    if not settings.debug:
        return ()
    networks = []
    for raw in (settings.webhook_dest_allowlist_cidrs or "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            networks.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            continue
    return tuple(networks)


def webhook_requires_https() -> bool:
    """False only on a development deployment that opted out."""
    settings = get_settings()
    return not (settings.debug and settings.webhook_allow_http)
