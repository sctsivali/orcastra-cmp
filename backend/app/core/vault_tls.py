"""TLS trust for every connection this backend makes to Vault.

VAULT_CACERT names a PEM bundle holding the CA that signed Vault's listener certificate, as the
Vault CLI reads it. A deployment whose Vault listens on https with a private CA (the Full installer
since its TLS listener) sets it; one on https with a public certificate, or on http inside a container
network (Mini), leaves it empty and gets the system trust store. It is never "skip verification":
the unseal keys and the backend's token travel on this connection.

important: a configured path that does not exist is still passed on, so the request fails and Vault
reads as unreachable. Falling back to the system store would let any certificate a public CA
signed for that name stand in for Vault.
"""

from __future__ import annotations

import os
from typing import Union


def vault_verify() -> Union[bool, str]:
    """The `verify` argument for a request to Vault: the configured CA bundle, else True."""
    try:
        from app.core.config import get_settings

        path = (getattr(get_settings(), "vault_cacert", "") or "").strip()
    except Exception:  # noqa: BLE001 - settings may not be loadable this early (encryption bootstrap)
        path = ""
    path = path or os.environ.get("VAULT_CACERT", "").strip()
    return path or True


__all__ = ["vault_verify"]
