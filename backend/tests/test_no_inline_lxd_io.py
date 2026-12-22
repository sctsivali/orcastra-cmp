"""Ratchet: LXD daemon calls never run inline on the event loop.

`test_no_inline_get_client.py` keeps the connect off the loop. This guard covers what follows it:
the daemon calls themselves. Each one is a synchronous HTTP round trip through pylxd with a (3, 8)
socket timeout, and an operation wait can hold for minutes. Inside an `async def` it parks the
worker's loop for that long, health probes included.

Recognised shapes, inside an `async def` and outside any nested `def` or `lambda` (a nested
function is the form that runs in a worker through run_blocking):

- the blocking helpers that talk to the daemon: `resolve_owner`, `wait_for_lxd_operation`,
  `is_clustered`, `cluster_member_names`, `list_project_configs`, `list_in_project`
- a raw API request: a chain through `.api` ending in `.get/.post/.put/.patch/.delete(...)`
- a pylxd collection call: `<x>.storage_pools|networks|profiles|instances|projects|images|
  certificates.get/all/create/exists(...)`
- a model write that waits: `.save(wait=...)` or `.delete(wait=...)`

An awaited call is async and never counts. The shapes are a heuristic, so the guard is a ratchet
over what it can see: counts may only go down.
"""

import ast
import unittest
from pathlib import Path
from typing import List

APP = Path(__file__).resolve().parents[1] / "app"

SAVED_MODELS = {"project", "profile", "network", "pool", "instance", "container", "volume", "acl"}

BLOCKING_HELPERS = {
    "_authenticate_cluster",
    "_dashboard_fingerprints",
    "_delete_incus_certificate",
    "_remove_orphaned_groups",
    "connect_or_get_client",
    "connect_with_vault_cert",
    "delete_certificate",
    "get_node_resources",
    "probe_connection",
    "read_key_roster",
    "replace_permissions",
    "set_description",
    "vault_kv_put",
    "vault_read",
    "wait_for_operation",
    "resolve_owner",
    "wait_for_lxd_operation",
    "is_clustered",
    "cluster_member_names",
    "list_project_configs",
    "list_in_project",
}
HTTP_VERBS = {"get", "post", "put", "patch", "delete"}
COLLECTIONS = {
    "storage_pools",
    "networks",
    "profiles",
    "instances",
    "projects",
    "images",
    "certificates",
}
COLLECTION_CALLS = {"get", "all", "create", "exists"}


def _chain(node: ast.AST) -> List[str]:
    """Attribute names from the root outwards: `client.api.networks[x].get` -> [client, api, networks, get]."""
    parts: List[str] = []
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Call)):
        if isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        elif isinstance(node, ast.Subscript):
            node = node.value
        else:
            node = node.func
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return list(reversed(parts))


def _is_daemon_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id in BLOCKING_HELPERS
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr in BLOCKING_HELPERS:
        return True
    chain = _chain(func)
    # A node held in a variable or returned by a helper: `node.put(...)`, `_volume_node(...).get(...)`.
    if len(chain) >= 2 and chain[-1] in HTTP_VERBS and chain[-2].split("_")[-1] == "node":
        return True
    if chain[-1] == "save" and len(chain) >= 2 and chain[-2] in SAVED_MODELS:
        return True
    if "api" in chain[:-1] and chain[-1] in HTTP_VERBS:
        return True
    if len(chain) >= 2 and chain[-2] in COLLECTIONS and chain[-1] in COLLECTION_CALLS:
        return True
    return func.attr in {"save", "delete"} and any(kw.arg == "wait" for kw in call.keywords)


def _offending_calls(tree: ast.AST) -> List[int]:
    offenders: List[int] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.async_depth = 0

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self.async_depth += 1
            self.generic_visit(node)
            self.async_depth -= 1

        def _sync_scope(self, node: ast.AST) -> None:
            depth, self.async_depth = self.async_depth, 0
            self.generic_visit(node)
            self.async_depth = depth

        visit_FunctionDef = _sync_scope
        visit_Lambda = _sync_scope

        def visit_Await(self, node: ast.Await) -> None:
            # The awaited call is async; its arguments are still evaluated on the loop.
            if isinstance(node.value, ast.Call):
                for arg in node.value.args:
                    self.visit(arg)
                for kw in node.value.keywords:
                    self.visit(kw.value)
                self.visit(node.value.func)
                return
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            if self.async_depth > 0 and _is_daemon_call(node):
                offenders.append(node.lineno)
            self.generic_visit(node)

    Visitor().visit(tree)
    return offenders


# Inline daemon-call ceilings per file. They may only go down: a new inline call fails, and a
# converted one fails until its count is lowered here. An explicit zero keeps a converted file in
# the ratchet. Counted per file so that edits which only shift lines do not move the baseline.
BASELINE = {
    # Converted: the detail and write handlers run their daemon calls in a bounded
    # worker (core/blocking.py run_peer_read, or the router's drained write lane).
    "app/routers/instances.py": 0,
    "app/routers/networks.py": 0,
    "app/routers/profiles.py": 0,
    "app/routers/storage_pools.py": 0,
    "app/routers/network_acls.py": 0,
    "app/routers/storage_volumes.py": 0,
    "app/routers/cluster_members.py": 0,
    "app/routers/cluster_registration.py": 0,
    "app/routers/lxd_server.py": 0,
    "app/routers/lxd_warnings.py": 0,
    # my_keys and cert_manager: a Vault read or write, not a daemon call. main: the reconnect of
    # stored clusters at startup, before the worker serves anything.
    "app/routers/my_keys.py": 1,
    "app/routers/cert_manager.py": 2,
    "app/main.py": 1,
    "app/routers/permissions.py": 0,
    "app/services/tag_service.py": 0,
}


class NoInlineLxdIoTest(unittest.TestCase):
    def test_no_new_inline_daemon_calls(self) -> None:
        found: dict = {}
        detail: List[str] = []
        for path in sorted(APP.rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except SyntaxError:  # pragma: no cover - a broken file fails elsewhere
                continue
            lines = _offending_calls(tree)
            if not lines:
                continue
            rel = str(path.relative_to(APP.parent))
            found[rel] = len(lines)
            detail.extend(f"{rel}:{line}" for line in lines)

        regressions = [
            f"{f}: {n} inline daemon calls, baseline allows {BASELINE.get(f, 0)}"
            for f, n in sorted(found.items())
            if n > BASELINE.get(f, 0)
        ]
        self.assertEqual(
            [],
            regressions,
            "new inline LXD daemon call(s) on an async path. Move the connect and the daemon "
            "calls into one plain function run by run_blocking or run_peer_read, as "
            "networks.update_network does.\n  " + "\n  ".join(detail),
        )

        improved = [
            f"{f}: now {found.get(f, 0)}, baseline says {n}"
            for f, n in sorted(BASELINE.items())
            if found.get(f, 0) < n
        ]
        self.assertEqual(
            [],
            improved,
            "inline daemon calls were removed. Lower the BASELINE counts to lock the improvement "
            "in:\n  " + "\n  ".join(improved),
        )

    def test_the_shapes_are_recognised(self) -> None:
        """The heuristic itself: what it must flag, and what it must leave alone."""
        source = '''
async def handler(client, project):
    owner = resolve_owner(client, "networks", project)
    client.api.networks["x"].get(params={})
    client.storage_pools.get("default")
    pool.save(wait=True)
    await run_blocking(lambda: client.api.get(), timeout=1)
    def worker():
        client.api.networks["x"].delete()
    await something(client.api.instances.get())
    data.get("key")
    _volume_node(client, "p").get(params={})
    cert_manager.vault.vault_read("path")
    project.save()
    body.get("node")
'''
        flagged = _offending_calls(ast.parse(source))
        # resolve_owner, api get, collection get, save(wait), and the argument evaluated on the loop
        self.assertEqual([3, 4, 5, 6, 10, 12, 13, 14], flagged)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
