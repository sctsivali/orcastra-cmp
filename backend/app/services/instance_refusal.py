"""The HTTP answer for an instance call the cluster or the dashboard refused."""

from fastapi import HTTPException

from app.core.error_sanitizer import cluster_error_text
from app.core.task_scope import caller_tier
from app.core.tenant_errors import cluster_refusal_text
from app.services.lxd.exceptions import InstanceRefusedError, LXDOperationError


def instance_refusal(exc: LXDOperationError, name: str, host: str) -> HTTPException:
    """404 when the instance is not there, 400 otherwise, worded for the caller's role."""
    if isinstance(exc, InstanceRefusedError):
        return HTTPException(status_code=400, detail=str(exc))
    if "not found" in str(exc).lower():
        missing = f"Instance {name} not found on {host}"
        return HTTPException(status_code=404, detail=missing if caller_tier() == "tenant" else cluster_error_text(exc))
    return HTTPException(status_code=400, detail=cluster_refusal_text(exc))
