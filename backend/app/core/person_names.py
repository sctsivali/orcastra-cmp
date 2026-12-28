"""What a Tenant reads in place of another person's identity.

A Tenant's instances are run by its provider, so logs, tasks, sessions, tags and access policies
name provider staff and other customers. A Tenant sees its own address and a label for everyone
else; Admin and Partner read identities as stored. Somebody with View Only on a cluster reads there
what happened, not who did it: its staff and customers are its holder's.
"""

from typing import Any, Dict, Optional

from app.core.org_scope import current_view_only_clusters

PROVIDER_LABEL = "Your provider"
OTHER_USER_LABEL = "Another user"
INTEGRATION_LABEL = "An integration"

_PROVIDER_ROLES = frozenset({"admin", "partner", "scheduler", "integration"})


def is_self(email: Any, caller_email: Optional[str]) -> bool:
    return bool(email and caller_email) and str(email).strip().lower() == caller_email.strip().lower()


def other_person_label(role: Any) -> str:
    """The label for someone else. An unknown role claims nothing about who they work for."""
    name = str(role or "").strip().lower().removeprefix("role_")
    return PROVIDER_LABEL if name in _PROVIDER_ROLES else OTHER_USER_LABEL


def only_looks_at(cluster_id: Any) -> bool:
    return cluster_id is not None and str(cluster_id) in current_view_only_clusters()


def hides_people(record: Dict[str, Any], *, tier: str) -> bool:
    """Whether this caller reads the record without the people in it."""
    return tier == "tenant" or only_looks_at(record.get("cluster_id"))


def hide_other_actor(record: Dict[str, Any], *, tier: str, caller_email: Optional[str]) -> Dict[str, Any]:
    """`record` with `actor_label` set, and without another party's identity where that is hidden."""
    record["actor_label"] = None
    if not hides_people(record, tier=tier):
        return record
    record["api_key_id"] = None
    if is_self(record.get("actor_email"), caller_email):
        return record
    kind = record.get("actor_kind")
    if tier != "tenant":
        record["actor_label"] = {"user": OTHER_USER_LABEL, "external": OTHER_USER_LABEL, "api_key": INTEGRATION_LABEL}.get(kind)
    elif kind == "user":
        record["actor_label"] = other_person_label(record.get("actor_role"))
    elif kind in ("api_key", "external"):
        # An integration key and a client on the cluster itself both belong to the provider.
        record["actor_label"] = PROVIDER_LABEL
    record["actor_email"] = None
    record["actor_role"] = None
    record["request_id"] = None
    return record


def session_for_tier(record: Dict[str, Any], *, tier: str, caller_email: Optional[str]) -> Dict[str, Any]:
    """One console session row, live or from the audit trail, as this tier may read it.

    A Tenant keeps what makes provider access visible (when, how long, the role and the
    break-glass mark) and reads a label instead of the person. A live row nests its user; an audit
    row holds it flat.
    """
    nested = isinstance(record.get("user"), dict)
    user = record["user"] if nested else record
    email_key, id_key, role_key = ("email", "id", "role") if nested else ("user_email", "user_id", "user_role")
    record["user_label"] = None
    if tier != "tenant":
        return record
    integration = record.get("integration")
    if integration:
        if is_self(integration.get("subject_email"), caller_email):
            # The caller's own visit through a console link; only the key is the provider's.
            record["integration"] = {**integration, "api_key_id": "", "app_name": PROVIDER_LABEL}
        else:
            record["integration"] = None
            record["user_label"] = PROVIDER_LABEL
        return record
    if is_self(user.get(email_key), caller_email):
        return record
    record["user_label"] = other_person_label(user.get(role_key))
    if nested:
        record["user"] = {**user, "email": "", "id": ""}
    else:
        record[email_key] = record[id_key] = ""
    return record
