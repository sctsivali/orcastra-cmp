"""What a Tenant reads in place of another person's identity.

A Tenant's instances are run by its provider, so logs, tasks, sessions, tags and access policies
name provider staff and other customers. A Tenant sees its own address and a label for everyone
else; Admin and Partner read identities as stored.
"""

from typing import Any, Dict, Optional

PROVIDER_LABEL = "Your provider"
OTHER_USER_LABEL = "Another user"

_PROVIDER_ROLES = frozenset({"admin", "partner", "scheduler", "integration"})


def is_self(email: Any, caller_email: Optional[str]) -> bool:
    return bool(email and caller_email) and str(email).strip().lower() == caller_email.strip().lower()


def other_person_label(role: Any) -> str:
    """The label for someone else. An unknown role claims nothing about who they work for."""
    name = str(role or "").strip().lower().removeprefix("role_")
    return PROVIDER_LABEL if name in _PROVIDER_ROLES else OTHER_USER_LABEL


def hide_other_actor(record: Dict[str, Any], *, tier: str, caller_email: Optional[str]) -> Dict[str, Any]:
    """`record` with `actor_label` set, and for a Tenant without another party's identity."""
    record["actor_label"] = None
    if tier != "tenant":
        return record
    record["api_key_id"] = None
    if is_self(record.get("actor_email"), caller_email):
        return record
    kind = record.get("actor_kind")
    if kind == "user":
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
