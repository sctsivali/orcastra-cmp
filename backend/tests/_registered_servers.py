"""A Vault that remembers cluster records, and servers that answer with a certificate, for tests that
register clusters. No socket is opened: `Servers` stands in for the two handshakes."""

from typing import Any, Dict, List, Optional

from app.core.vault_client import VaultClientError
from app.services.lxd_cert_manager import LXDCertificateManager
from app.services.lxd_certs import pinning

ROOT = "secret/data/clusters"


class MemoryVault:
    def __init__(self) -> None:
        self.records: Dict[str, Dict[str, Any]] = {}
        self.unreadable: Optional[str] = None

    def vault_read(self, path: str, use_cache: bool = True) -> Dict[str, Any]:
        if self.unreadable and self.unreadable in path:
            raise VaultClientError("Vault read failed: 503", status_code=503)
        if path not in self.records:
            raise VaultClientError("Vault read failed: 404", status_code=404)
        return dict(self.records[path])

    def vault_list(self, path: str, use_cache: bool = True) -> List[str]:
        return sorted({key[len(ROOT) + 1:].split("/")[0] + "/" for key in self.records})

    def vault_kv_put(self, path: str, data: Dict[str, Any]) -> None:
        self.records[path] = dict(data)

    def add(self, cluster_id: str, endpoint: str, *, pin: Optional[str] = None, trusted: bool = True, **fields: Any) -> None:
        """A record as registration leaves it; `trusted` adds what only an authenticated answer writes."""
        self.records[f"{ROOT}/{cluster_id}/metadata"] = {
            "display_name": cluster_id, "endpoint": endpoint,
            **({pinning.FINGERPRINT_FIELD: pin, pinning.TRUST_FIELD: "tofu",
                pinning.PINNED_AT_FIELD: "2026-12-01T00:00:00+00:00"} if pin else {}),
            **({"clustered": False, pinning.CONFIRMED_FIELD: pin or fields.get(pinning.SEEN_FIELD)} if trusted else {}),
            **fields,
        }

    def metadata(self, cluster_id: str) -> Dict[str, Any]:
        return self.records[f"{ROOT}/{cluster_id}/metadata"]


class Servers:
    """What each address presents: a certificate name, and whether a public CA vouches for it."""

    def __init__(self, monkeypatch: Any) -> None:
        self.certificates: Dict[str, str] = {}
        self.public: set = set()
        self.looked = 0
        monkeypatch.setattr(pinning, "fetch_server_fingerprint", self._presented)
        monkeypatch.setattr(pinning, "fetch_public_ca_fingerprint", self._vouched)

    def answer(self, endpoint: str, certificate: str, *, public: bool = False) -> None:
        self.certificates[endpoint] = certificate
        if public:
            self.public.add(endpoint)

    def _presented(self, endpoint: str, **_limits: Any) -> Optional[str]:
        self.looked += 1
        return self.certificates.get(endpoint)

    def _vouched(self, endpoint: str, **_limits: Any) -> Optional[str]:
        return self.certificates.get(endpoint) if endpoint in self.public else None


def manager(vault: MemoryVault) -> LXDCertificateManager:
    return LXDCertificateManager(vault_client=vault, clusters_path=ROOT)
