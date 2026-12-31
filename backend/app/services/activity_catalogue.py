"""The audit catalogue: every action the console emits, its category and its severity.

The catalogue is data. `activity_logger` re-exports every name here, so callers and tests may
import it from either module.
"""

from enum import Enum


class EventCategory(str, Enum):
    """Event categories for audit logging."""
    IDENTITY = "identity"
    LXD_INFRA = "lxd_infra"
    STORAGE = "storage"
    NETWORK = "network"
    ADMIN = "admin"
    SETTINGS = "settings"
    VAULT = "vault"
    # The dashboard reporting a fault in what it depends on (services/ops_events.py).
    OPERATIONS = "operations"


class EventSeverity(str, Enum):
    """Event severity levels."""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


# Action to category mapping
ACTION_CATEGORIES = {
    # Identity
    "auth.login": EventCategory.IDENTITY,
    "auth.logout": EventCategory.IDENTITY,
    "auth.token.refresh": EventCategory.IDENTITY,
    "user.ssh_key.create": EventCategory.IDENTITY,
    "user.ssh_key.delete": EventCategory.IDENTITY,
    # Hands out a private key, and removes the LXD groups that give every key its permissions.
    "user.ssh_key.download": EventCategory.IDENTITY,
    "user.ssh_key.groups_cleanup": EventCategory.IDENTITY,
    "user.ssh_key.activity.export": EventCategory.IDENTITY,
    # Who may do what on the cluster itself, outside the dashboard's own roles.
    "lxd.group.create": EventCategory.IDENTITY,
    "lxd.group.update": EventCategory.IDENTITY,
    "lxd.group.delete": EventCategory.IDENTITY,
    "lxd.group.identity.add": EventCategory.IDENTITY,
    "lxd.group.identity.remove": EventCategory.IDENTITY,
    "lxd.identity.delete": EventCategory.IDENTITY,
    
    # LXD Infrastructure
    "server.config.update": EventCategory.LXD_INFRA,
    "warning.delete": EventCategory.LXD_INFRA,
    "cluster.register": EventCategory.LXD_INFRA,
    # An Administrator registering a server that looks like one already registered.
    "cluster.register.same_server": EventCategory.LXD_INFRA,
    "cluster.delete": EventCategory.LXD_INFRA,
    "cluster.auth_check": EventCategory.LXD_INFRA,
    # The dashboard's own client certificate on a cluster: replacing it, and removing the trust
    # entry of one it replaced.
    "cluster.certificate.renew": EventCategory.LXD_INFRA,
    "cluster.certificate.activate": EventCategory.LXD_INFRA,
    "cluster.certificate.cancel": EventCategory.LXD_INFRA,
    "cluster.certificate.regenerate": EventCategory.LXD_INFRA,
    "cluster.certificate.trust_remove": EventCategory.LXD_INFRA,
    # The cluster's own server certificate as this console pinned it: the first pin, a publicly
    # trusted renewal accepted without an operator, and an Administrator's deliberate re-pin.
    "cluster.server_certificate.pin": EventCategory.LXD_INFRA,
    "cluster.server_certificate.renew": EventCategory.LXD_INFRA,
    "cluster.server_certificate.repin": EventCategory.LXD_INFRA,
    "instance.create": EventCategory.LXD_INFRA,
    "instance.start": EventCategory.LXD_INFRA,
    "instance.stop": EventCategory.LXD_INFRA,
    "instance.restart": EventCategory.LXD_INFRA,
    "instance.delete": EventCategory.LXD_INFRA,
    "instance.migrate": EventCategory.LXD_INFRA,
    "instance.snapshot.create": EventCategory.LXD_INFRA,
    "instance.snapshot.restore": EventCategory.LXD_INFRA,
    "instance.snapshot.delete": EventCategory.LXD_INFRA,
    "instance.snapshot.billing_override": EventCategory.LXD_INFRA,
    # Orcastra's own recurring snapshots. Registered explicitly: an unregistered action falls
    # through to LXD_INFRA/MEDIUM silently.
    "instance.snapshot.schedule.create": EventCategory.LXD_INFRA,
    "instance.snapshot.schedule.update": EventCategory.LXD_INFRA,
    "instance.snapshot.schedule.delete": EventCategory.LXD_INFRA,
    "instance.snapshot.schedule.run": EventCategory.LXD_INFRA,
    "instance.snapshot.schedule.pruned": EventCategory.LXD_INFRA,
    "instance.snapshot.schedule.paused": EventCategory.LXD_INFRA,
    "instance.snapshot.schedule.missed": EventCategory.LXD_INFRA,
    "volume.snapshot.create": EventCategory.STORAGE,
    "volume.snapshot.restore": EventCategory.STORAGE,
    "volume.snapshot.delete": EventCategory.STORAGE,
    "vm.create": EventCategory.LXD_INFRA,
    "vm.start": EventCategory.LXD_INFRA,
    "vm.stop": EventCategory.LXD_INFRA,
    "vm.restart": EventCategory.LXD_INFRA,
    "vm.delete": EventCategory.LXD_INFRA,
    "project.create": EventCategory.LXD_INFRA,
    "project.delete": EventCategory.LXD_INFRA,
    "profile.create": EventCategory.LXD_INFRA,
    "profile.update": EventCategory.LXD_INFRA,
    "profile.delete": EventCategory.LXD_INFRA,
    "image.copy": EventCategory.LXD_INFRA,
    "image.delete": EventCategory.LXD_INFRA,
    
    # Storage
    "storage.pool.create": EventCategory.STORAGE,
    "storage.pool.delete": EventCategory.STORAGE,
    "storage.volume.create": EventCategory.STORAGE,
    "storage.volume.delete": EventCategory.STORAGE,
    "storage.volume.update": EventCategory.STORAGE,
    "storage.volume.resize": EventCategory.STORAGE,
    
    # Network
    "network.create": EventCategory.NETWORK,
    "network.delete": EventCategory.NETWORK,
    "network.acl.create": EventCategory.NETWORK,
    "network.acl.delete": EventCategory.NETWORK,
    "network.acl.update": EventCategory.NETWORK,
    
    # Admin
    "terminal.session.create": EventCategory.ADMIN,
    "console.session.create": EventCategory.ADMIN,
    # The console toolbar (routers/console_actions.py): a key combination sent, a screenshot taken.
    "console.keys.send": EventCategory.ADMIN,
    "console.screenshot.take": EventCategory.ADMIN,
    # The key-authenticated surface. `integration.instance.exec` and `integration.instance.files`
    # are the API-key equivalents of the two session actions above: they reach inside a guest.
    # `integration.proxy.request` covers everything else that goes through the raw proxy.
    "integration.instance.exec": EventCategory.ADMIN,
    "integration.instance.files": EventCategory.ADMIN,
    # Seeing and driving a guest's graphical session. Separate names let an alert tell an agent
    # looking at a screen from one typing into it.
    "desktop_control.consent.set": EventCategory.ADMIN,
    "integration.instance.desktop_view": EventCategory.ADMIN,
    "integration.instance.desktop_input": EventCategory.ADMIN,
    "integration.instance.desktop_clipboard": EventCategory.ADMIN,
    "integration.proxy.request": EventCategory.ADMIN,
    # Console links (routers/integrations_console.py, routers/console_launch.py): a key minting a
    # link for its customer, the customer's browser opening it, and each socket it then opens.
    "integration.instance.console_ticket": EventCategory.ADMIN,
    "integration.instance.credentials_read": EventCategory.ADMIN,
    "integration.image.export": EventCategory.ADMIN,
    "integration.instance.console_launch": EventCategory.ADMIN,
    "integration.instance.console_open": EventCategory.ADMIN,
    # A key setting the snapshot-schedule config keys. The write is not refused, so this record
    # is the only control over it.
    "integration.instance.config.policy_key_write": EventCategory.ADMIN,
    # Credential lifecycle. The actor here is a human operator holding a JWT, not the key,
    # so these carry the operator in `actor` and the key only as an annotation in details.
    "integration.api_key.create": EventCategory.ADMIN,
    "integration.api_key.capabilities.update": EventCategory.ADMIN,
    "integration.api_key.revoke": EventCategory.ADMIN,
    # A new secret for the same key id. It hands the caller a working credential, so it ranks
    # with the grant-shaped actions beside it.
    "integration.api_key.secret.rotate": EventCategory.ADMIN,
    "integration.api_key.delete": EventCategory.ADMIN,
    # Someone asking for a registered cluster, and the people who run it answering.
    "cluster.access.request": EventCategory.ADMIN,
    "cluster.access.approve": EventCategory.ADMIN,
    "cluster.access.complete": EventCategory.ADMIN,
    "cluster.access.decline": EventCategory.ADMIN,
    "cluster.access.retry": EventCategory.ADMIN,
    "cluster.access.remove": EventCategory.ADMIN,
    # An integration push moving its creator's unbound cluster into an organization.
    "integration.cluster.rebind": EventCategory.ADMIN,
    # An Administrator moving a synced organization to another owner key. The owner is the only
    # key that may sync the organization, write its members and policies and provision for it.
    "integration.organization.owner.transfer": EventCategory.ADMIN,
    # Add-ons. Installing one hands a third party a credential into an organization, so the
    # grant-shaped actions are high severity and the descriptive ones are not.
    "extension.register": EventCategory.SETTINGS,
    "extension.update": EventCategory.SETTINGS,
    "extension.delete": EventCategory.SETTINGS,
    "extension.install": EventCategory.ADMIN,
    "extension.install.rescope": EventCategory.ADMIN,
    "extension.install.suspend": EventCategory.ADMIN,
    "extension.install.resume": EventCategory.ADMIN,
    "extension.install.credential.rotate": EventCategory.ADMIN,
    "extension.install.settings": EventCategory.SETTINGS,
    "extension.install.uninstall": EventCategory.ADMIN,
    "extension.install.scope_narrowed": EventCategory.ADMIN,
    "extension.credential.orphan_revoked": EventCategory.ADMIN,
    "extension.webhook.subscribe": EventCategory.SETTINGS,
    "extension.webhook.unsubscribe": EventCategory.SETTINGS,
    "extension.webhook.secret.rotate": EventCategory.ADMIN,
    "extension.webhook.redeliver": EventCategory.ADMIN,
    "extension.webhook.suspended": EventCategory.ADMIN,
    # A destructive proxy call removes the same resource the dashboard's own endpoint would, so
    # it is named for the act. Under `integration.proxy.request` it would not be high severity,
    # and an alert on `image.delete` would miss the API-key route.
    "integration.image.delete": EventCategory.LXD_INFRA,
    "integration.instance.delete": EventCategory.LXD_INFRA,
    "integration.network.delete": EventCategory.LXD_INFRA,
    "integration.project.delete": EventCategory.LXD_INFRA,
    "integration.profile.delete": EventCategory.LXD_INFRA,
    "integration.certificate.delete": EventCategory.LXD_INFRA,
    "integration.storage.pool.delete": EventCategory.LXD_INFRA,
    "integration.storage.volume.delete": EventCategory.LXD_INFRA,
    "admin.audit.view": EventCategory.ADMIN,
    
    # Settings
    "user.preference.update": EventCategory.SETTINGS,
    "tag.create": EventCategory.SETTINGS,
    "tag.assign": EventCategory.SETTINGS,
    "tag.remove": EventCategory.SETTINGS,
    
    # Vault
    "vault.secret.read": EventCategory.VAULT,
    "vault.secret.write": EventCategory.VAULT,
    "vault.secret.delete": EventCategory.VAULT,
    "vault.cert.generate": EventCategory.VAULT,
    "vault.cert.list": EventCategory.VAULT,
    "vault.kv.put": EventCategory.VAULT,
    "vault.kv.list": EventCategory.VAULT,
    "vault.health.check": EventCategory.VAULT,
    # Unsealing from Host Health. The share itself is never part of any record.
    "vault.unseal.submit": EventCategory.VAULT,
    "vault.unseal.reset": EventCategory.VAULT,
    "vault.unsealed": EventCategory.VAULT,
    # A dashboard dependency (Vault, logging, IdP, Postgres, Redis, disk) changed state.
    "host_health.transition": EventCategory.ADMIN,

    # LXD service-layer operations (distinct from router-layer actions)
    "lxd.instance.create": EventCategory.LXD_INFRA,
    "lxd.instance.start": EventCategory.LXD_INFRA,
    "lxd.instance.stop": EventCategory.LXD_INFRA,
    "lxd.instance.restart": EventCategory.LXD_INFRA,
    "lxd.instance.delete": EventCategory.LXD_INFRA,
    "lxd.project.create": EventCategory.LXD_INFRA,
    "lxd.project.update": EventCategory.LXD_INFRA,
    "lxd.project.delete": EventCategory.LXD_INFRA,
    "lxd.image.copy": EventCategory.LXD_INFRA,
    "lxd.image.delete": EventCategory.LXD_INFRA,
    "lxd.connection.establish": EventCategory.LXD_INFRA,
    "lxd.connection.remove": EventCategory.LXD_INFRA,
    "lxd.connection.reconnect": EventCategory.LXD_INFRA,
    # Cluster management
    "cluster.location.update": EventCategory.ADMIN,

    # The task journal behind the bottom panel. Cancelling ends work someone else started, and
    # the follower's election and loss are the two facts an operator reads when the panel says
    # "Journal paused".
    "task.cancel": EventCategory.LXD_INFRA,
    "task.journal.prune": EventCategory.ADMIN,
    "task.journal.follower.elected": EventCategory.ADMIN,
    "task.journal.follower.lost": EventCategory.ADMIN,
    # Dashboard uploads: the accepted and terminal records the journal turns into an upload task.
    "image.upload.import": EventCategory.LXD_INFRA,
    "storage.iso.upload.import": EventCategory.STORAGE,
    # Registered so the cluster log's category column says what they are, rather than the
    # LXD_INFRA/MEDIUM fallback.
    "audit.view": EventCategory.ADMIN,
    "extension.version.publish": EventCategory.SETTINGS,
    "file.push": EventCategory.ADMIN,
    # The file explorer (services/instance_files). `file.browse` says a person looked inside a
    # guest; `file.browse.granted` is the same under a break-glass grant, recorded every time.
    "file.browse": EventCategory.ADMIN,
    "file.browse.granted": EventCategory.ADMIN,
    "file.read": EventCategory.ADMIN,
    "file.download": EventCategory.ADMIN,
    "file.upload": EventCategory.ADMIN,
    "file.upload.start": EventCategory.ADMIN,
    "file.upload.abort": EventCategory.ADMIN,
    "file.upload.purge": EventCategory.ADMIN,
    "file.download.start": EventCategory.ADMIN,
    "file.edit": EventCategory.ADMIN,
    "file.create": EventCategory.ADMIN,
    "file.mkdir": EventCategory.ADMIN,
    "file.rename": EventCategory.ADMIN,
    "file.chmod": EventCategory.ADMIN,
    "file.chown": EventCategory.ADMIN,
    "file.delete": EventCategory.ADMIN,
    # The credentials panel (services/guest_credentials): a guest's accounts, passwords and SSH
    # keys. `guest.account.view` is recorded once per person and instance per quarter hour;
    # `.granted` is the same under a break-glass grant, every time.
    "guest.account.view": EventCategory.ADMIN,
    "guest.account.view.granted": EventCategory.ADMIN,
    "guest.account.create": EventCategory.ADMIN,
    "guest.account.sudo": EventCategory.ADMIN,
    "guest.password.set": EventCategory.ADMIN,
    "guest.password.lock": EventCategory.ADMIN,
    "guest.authorized_key.add": EventCategory.ADMIN,
    "guest.authorized_key.remove": EventCategory.ADMIN,
    "instance.rebuild": EventCategory.LXD_INFRA,
    "instance.rebuild.requested": EventCategory.LXD_INFRA,
    "instance.autostart": EventCategory.LXD_INFRA,
    "instance.nic.address": EventCategory.NETWORK,
    "integration.mcp.tool_call": EventCategory.ADMIN,
    "rbac.access_denied": EventCategory.IDENTITY,
    # A tenant's access over the paid term OrcaHub sells (core/tenant_term.py): granted or changed
    # by provisioning, narrowed to viewing when the term ends, ended or revoked.
    "tenant.access.provision": EventCategory.ADMIN,
    "tenant.access.update": EventCategory.ADMIN,
    "tenant.access.revoke": EventCategory.ADMIN,
    "tenant.access.read_only": EventCategory.ADMIN,
    "tenant.access.expire": EventCategory.ADMIN,
    # Access rules that outlived what they named (services/instance_grants.py, tenant_rule_audit.py).
    "instance.access.revoke": EventCategory.ADMIN,
    "project.access.revoke": EventCategory.ADMIN,
    "tenant.rule.orphan_detected": EventCategory.ADMIN,
    "tenant.rule.remove": EventCategory.ADMIN,
    # Organizations and the clusters they hold (routers/organizations.py).
    "organization.create": EventCategory.ADMIN,
    "organization.update": EventCategory.ADMIN,
    "organization.delete": EventCategory.ADMIN,
    "organization.cluster.bind": EventCategory.ADMIN,
    "organization.cluster.unbind": EventCategory.ADMIN,
    "organization.purchase.end": EventCategory.ADMIN,
    # Who joined or left an organization, and what OrcaHub answered (services/member_removals.py).
    "organization.member.add": EventCategory.ADMIN,
    "organization.member.role": EventCategory.ADMIN,
    "organization.member.remove": EventCategory.ADMIN,
    "organization.member.remove_delivered": EventCategory.ADMIN,
    # Branding (services/branding/store.py, provider_link.py)
    "organization.branding.update": EventCategory.SETTINGS,
    "organization.branding.reset": EventCategory.SETTINGS,
    "organization.branding.provider.set": EventCategory.SETTINGS,
    "deployment.branding.update": EventCategory.SETTINGS,
    "deployment.branding.reset": EventCategory.SETTINGS,
    "deployment.credential_source.create": EventCategory.SETTINGS,
    "deployment.credential_source.update": EventCategory.SETTINGS,
    "deployment.credential_source.delete": EventCategory.SETTINGS,
    "deployment.credential_source.test": EventCategory.SETTINGS,
    # An Administrator reading the public release manifest now (routers/release_status.py)
    "system.release_check.run": EventCategory.ADMIN,
    # An Administrator reading Ubuntu's kernel CVE records now (routers/security_advisories.py)
    "system.kernel_cve_check.run": EventCategory.ADMIN,
    # Operational events (services/ops_events.py), one per catalogue code.
    "system.vault.token_refused": EventCategory.OPERATIONS,
    "system.vault.token_expiring": EventCategory.OPERATIONS,
    "system.vault.token_renewal_failed": EventCategory.OPERATIONS,
    "system.vault.token_renewed": EventCategory.OPERATIONS,
    "system.cluster.certificate_expiring": EventCategory.OPERATIONS,
    "system.cluster.certificate_expired": EventCategory.OPERATIONS,
}

# The operational event actions (services/ops_events.py). core/task_scope.py lets exactly these,
# on a cluster row, past a partner's project bound.
OPS_EVENT_ACTIONS = frozenset(
    action for action, category in ACTION_CATEGORIES.items() if category == EventCategory.OPERATIONS
)

# The dashboard opening, reopening or dropping its own connection to a cluster. It happens under
# whichever request needed the cluster, so it is nobody's action and reaches Admin only.
CONNECTION_ACTIONS = frozenset({
    "lxd.connection.establish", "lxd.connection.reconnect", "lxd.connection.remove",
})
# Who asked for a cluster and who answered (services/cluster_access).
CLUSTER_ACCESS_PREFIX = "cluster.access."
# Who brought a cluster in or pinned its certificate again, with the server's address.
REGISTRATION_ACTIONS = frozenset({"cluster.register", "cluster.server_certificate.repin"})
# What the dashboard does underneath a request. The request has a record of its own, so these are
# left out of a person's own activity.
PLUMBING_ACTIONS = CONNECTION_ACTIONS | frozenset({
    "vault.kv.put", "vault.secret.write", "vault.secret.delete", "vault.cert.generate",
})

# High severity actions
HIGH_SEVERITY_ACTIONS = {
    # Each decides who reaches a cluster and whose keys are narrowed there.
    "organization.delete",
    "organization.cluster.bind",
    "organization.cluster.unbind",
    "organization.purchase.end",
    # Each changes who can reach a cluster, or how it runs, past the dashboard's own checks.
    "server.config.update",
    "lxd.group.create",
    "lxd.group.update",
    "lxd.group.delete",
    "lxd.group.identity.add",
    "lxd.group.identity.remove",
    "lxd.identity.delete",
    # Each brings Vault one step closer to releasing every secret it holds.
    "vault.unseal.submit",
    "vault.unseal.reset",
    "vault.unsealed",
    "cluster.register",
    "cluster.delete",
    # Both change who the cluster trusts: a regenerate cuts the dashboard off until trust is added,
    # and a removal revokes a certificate on a live cluster.
    "cluster.certificate.regenerate",
    "cluster.certificate.trust_remove",
    # Both change which certificate the console accepts as this cluster.
    "cluster.server_certificate.renew",
    "cluster.server_certificate.repin",
    "instance.delete",
    "instance.snapshot.restore",
    "instance.snapshot.delete",
    "instance.snapshot.billing_override",
    # `.pruned` destroys a restore point, so it ranks with instance.snapshot.delete beside it.
    # `.paused` and `.delete` are how an operator learns their backups stopped.
    "instance.snapshot.schedule.delete",
    "instance.snapshot.schedule.pruned",
    "instance.snapshot.schedule.paused",
    "volume.snapshot.restore",
    "volume.snapshot.delete",
    "vm.delete",
    "project.delete",
    "storage.pool.delete",
    "storage.volume.delete",
    "image.delete",
    "network.delete",
    "terminal.session.create",
    "console.session.create",
    "file.browse.granted",
    "file.download",
    "file.delete",
    # Each lets someone in, or keeps someone out, of a guest.
    "guest.account.view.granted",
    "guest.account.create",
    "guest.account.sudo",
    "guest.password.set",
    "guest.password.lock",
    "guest.authorized_key.add",
    "guest.authorized_key.remove",
    "integration.instance.exec",
    "integration.instance.config.policy_key_write",
    "integration.instance.files",
    "desktop_control.consent.set",
    "integration.instance.desktop_view",
    "integration.instance.desktop_input",
    "integration.instance.desktop_clipboard",
    # Each hands a session inside the guest to whoever holds the link.
    "integration.instance.console_ticket",
    "integration.instance.console_open",
    # Hands an app's secrets to the key holder.
    "integration.instance.credentials_read",
    # Hands a whole guest disk to the key holder.
    "integration.image.export",
    "integration.api_key.create",
    "integration.api_key.capabilities.update",
    "integration.api_key.revoke",
    "integration.api_key.secret.rotate",
    "integration.api_key.delete",
    # Each one changes who can reach a cluster.
    "cluster.access.approve",
    "cluster.access.complete",
    "cluster.access.remove",
    "integration.cluster.rebind",
    "integration.organization.owner.transfer",
    "extension.install",
    "extension.install.rescope",
    "extension.install.resume",
    "extension.install.credential.rotate",
    "extension.credential.orphan_revoked",
    "extension.webhook.secret.rotate",
    "extension.webhook.redeliver",
    "integration.image.delete",
    "integration.instance.delete",
    "integration.network.delete",
    "integration.project.delete",
    "integration.profile.delete",
    "integration.certificate.delete",
    "integration.storage.pool.delete",
    "integration.storage.volume.delete",
    "break_glass.grant.create",
    "break_glass.grant.revoke",
    "user.ssh_key.create",
    "user.ssh_key.delete",
    "user.ssh_key.download",
    "user.ssh_key.groups_cleanup",
    # The sign-in page and every account without branding of its own show it.
    "deployment.branding.update",
    "deployment.branding.reset",
    # Decides which guest files and keys integration keys may read secrets from.
    "deployment.credential_source.create",
    "deployment.credential_source.update",
    "deployment.credential_source.delete",
    # Both end a buyer's access to a project they paid for.
    "tenant.access.revoke",
    "tenant.access.expire",
    "vault.cert.generate",
    "vault.secret.write",
    "vault.secret.delete",
    # Service-layer high severity
    "lxd.instance.delete",
    "lxd.project.delete",
    "lxd.connection.establish",
    "lxd.connection.remove",
    "lxd.connection.reconnect",
    # Ends work another operator started.
    "task.cancel",
    "instance.rebuild",
    # Erases a root disk; on record before the cluster sees the change.
    "instance.rebuild.requested",
    "file.push",
}
