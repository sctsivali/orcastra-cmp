"""Erase a deregistered cluster's documents from Vault, and say which ones are still there.

KV v2 needs two deletes per document: the data path hides the current version, the metadata path
removes every version and the name from LIST. Only the second erases the cluster's private key, so
it alone decides whether a document is gone.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, Awaitable, Callable, List, Sequence

logger = logging.getLogger(__name__)

DOCUMENTS = ("metadata", "secrets", "certs", "pending_certs")
BATCH_SECONDS = 20.0
RETRY_PAUSE_SECONDS = 1.0


async def _delete_each(delete: Callable[[str], Any], folder: str, names: Sequence[str], cluster_id: str) -> List[str]:
    """Delete `names` side by side within BATCH_SECONDS. Returns the ones Vault did not confirm."""
    loop = asyncio.get_running_loop()
    # A manual executor with shutdown(wait=False): a `with` block would wait for a slow Vault again
    # on the way out.
    executor = ThreadPoolExecutor(max_workers=max(1, len(names)))
    try:
        # One copy of the context per call: a copy cannot be entered by two threads at once.
        calls = {
            name: loop.run_in_executor(
                executor, partial(contextvars.copy_context().run, delete, f"{folder}/{name}")
            )
            for name in names
        }
        await asyncio.wait(calls.values(), timeout=BATCH_SECONDS)
    finally:
        executor.shutdown(wait=False)
    unconfirmed = []
    for name, call in calls.items():
        if not call.done():
            # Its late answer has no reader; asking for it keeps asyncio from reporting it as lost.
            call.add_done_callback(lambda done: done.cancelled() or done.exception())
            logger.warning("Deleting %s of %s from Vault ran past %ss", name, cluster_id, BATCH_SECONDS)
        elif call.exception() is not None:
            logger.warning("Could not delete %s of %s from Vault: %s", name, cluster_id, call.exception())
        else:
            continue
        unconfirmed.append(name)
    return unconfirmed


async def erase_cluster(
    cert_manager: Any, cluster_id: str, *, registered_again: Callable[[], Awaitable[bool]],
) -> List[str]:
    """Delete everything Vault holds for the cluster. Returns the documents still there, or [].

    A delete that Vault did not confirm is tried once more, then the registry is asked: a delete can
    land although its answer was lost. Only a list Vault itself answered proves the cluster is gone,
    never the last known one. Nothing is tried again for an id registered again meanwhile: what is
    there then belongs to that registration.
    """
    vault = cert_manager.vault
    data = f"{cert_manager.clusters_path}/{cluster_id}"
    metadata = data.replace("/data/", "/metadata/", 1)
    await _delete_each(vault.vault_delete, data, DOCUMENTS, cluster_id)
    left = await _delete_each(vault.vault_delete_metadata, metadata, DOCUMENTS, cluster_id)
    if left:
        await asyncio.sleep(RETRY_PAUSE_SECONDS)
        if await registered_again():
            return []
        left = await _delete_each(vault.vault_delete_metadata, metadata, left, cluster_id)
    if left:
        registry = await asyncio.to_thread(cert_manager.read_registry, False)
        if registry.source == "vault" and cluster_id not in registry.cluster_ids:
            return []
    return left
