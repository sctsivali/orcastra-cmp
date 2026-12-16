"""The instance a console link names, read from its cluster.

A link is minted for an instance by name. The name alone could later belong to another instance
(the first deleted or moved, a new one created under the same name in the same project), so the
link also records the instance's `volatile.uuid` and every socket opened from it checks it again.
"""

import logging
from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException
from pylxd.exceptions import NotFound

from app.core.blocking import BlockingPoolFull, BlockingTimeout
from app.core.lxd_path import safe_segment

logger = logging.getLogger(__name__)

# LXD's running state. A stopped instance has no console to show and no shell to start.
RUNNING = 103


@dataclass(frozen=True)
class InstanceFacts:
    instance_type: str
    status_code: int
    status: str
    # None where the server reports no volatile.uuid; the identity check is then skipped.
    uuid: Optional[str]


def refusal(code: str, status_code: int, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _unreachable(cluster_id: str) -> HTTPException:
    return refusal("cluster_unreachable", 503, f"Cluster '{cluster_id}' did not answer. Try again shortly.")


def _read_blocking(cluster_id: str, project: str, instance: str) -> InstanceFacts:
    from app.services.lxd_ws import lxd_client

    client = lxd_client(cluster_id)
    if client is None:
        raise _unreachable(cluster_id)
    response = client.api.instances[safe_segment(instance)].get(params={"project": project}, timeout=(3, 10))
    metadata = (response.json() or {}).get("metadata") or {}
    config = metadata.get("config") if isinstance(metadata.get("config"), dict) else {}
    uuid = config.get("volatile.uuid")
    return InstanceFacts(
        instance_type=str(metadata.get("type") or "container"),
        status_code=int(metadata.get("status_code") or 0),
        status=str(metadata.get("status") or "Unknown"),
        uuid=str(uuid) if isinstance(uuid, str) and uuid else None,
    )


async def instance_facts(cluster_id: str, project: str, instance: str) -> InstanceFacts:
    """The instance as its cluster reports it. 404 when it does not exist, 503 when unreachable."""
    from app.services.lxd_ws import session_io

    try:
        return await session_io(
            _read_blocking, cluster_id, project, instance,
            label=f"console link instance read {instance}@{cluster_id}", host=cluster_id,
        )
    except NotFound:
        raise refusal(
            "instance_not_found", 404, f"Instance '{instance}' does not exist in project '{project}'.",
        ) from None
    except HTTPException:
        raise
    except (BlockingTimeout, BlockingPoolFull):
        raise _unreachable(cluster_id) from None
    except Exception as exc:  # noqa: BLE001 - a cluster error is reported without its text
        logger.warning("Console link: instance read failed on %s: %s", cluster_id, type(exc).__name__)
        raise _unreachable(cluster_id) from None
