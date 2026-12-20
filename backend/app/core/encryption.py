"""Fernet encryption for sensitive values (certificates, tokens, passwords) cached in Redis."""

import logging
import os
import base64
import threading
import time
from typing import Optional, Any, Tuple
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

logger = logging.getLogger(__name__)

_ENVELOPE_PREFIX = "Z0FBQUFB"

# How often a worker on a fallback key asks Vault again. The connection sweep calls every 30 s.
REFRESH_INTERVAL_SECONDS = 30.0


def _read_vault_key() -> Tuple[Optional[bytes], bool]:
    """(key, unreadable): the Fernet key stored in Vault, and whether Vault failed to answer.

    (None, False) when Vault is not configured or answered without a key; (None, True) when it was
    configured and did not answer with a key or a 404 (sealed, down, refusing the token).
    Expected Vault path: secret/data/orcastra/encryption-key, data {"key": "<fernet-base64-key>"}.
    """
    try:
        import requests

        vault_addr = os.environ.get('VAULT_ADDR')
        vault_token = os.environ.get('VAULT_TOKEN')
        vault_enabled = os.environ.get('VAULT_ENABLED', 'false').lower() == 'true'

        if not vault_enabled or not vault_addr or not vault_token:
            logger.debug("Vault not configured for encryption key fetch")
            return None, False

        key_path = os.environ.get('VAULT_ENCRYPTION_KEY_PATH', 'secret/data/orcastra/encryption-key')
        url = f"{vault_addr.rstrip('/')}/v1/{key_path}"

        from app.core.vault_tls import vault_verify

        response = requests.get(
            url,
            headers={"X-Vault-Token": vault_token},
            timeout=(2, 3),
            verify=vault_verify(),
        )

        if response.status_code == 404:
            logger.debug(f"Encryption key not found in Vault at {key_path}")
            return None, False

        response.raise_for_status()
        data = response.json()

        # KV v2 nests the payload under data.data.
        if "data" in data and "data" in data["data"]:
            key_data = data["data"]["data"]
        else:
            key_data = data.get("data", {})

        key_str = key_data.get("key")
        if not key_str:
            logger.warning(f"No 'key' field in Vault path {key_path}")
            return None, False

        key = key_str.encode() if isinstance(key_str, str) else key_str
        Fernet(key)  # Raises on an invalid key.

        logger.info(f"Using encryption key from Vault ({key_path})")
        return key, False

    except Exception as e:
        # Vault was configured and did not answer with a key or a 404: the caller holds or is about
        # to use a fallback key its siblings may not share.
        logger.debug(f"Could not fetch encryption key from Vault: {e}")
        return None, True


class EncryptionError(Exception):
    """Exception raised for encryption/decryption errors."""
    pass


class DataEncryption:
    """Encrypts and decrypts sensitive values with Fernet (AES-128 in CBC mode)."""

    # Where the key came from: "provided", "vault", "environment" or "derived". With
    # vault_unreadable, Vault was configured but could not be read when this worker first needed the
    # key, so it holds a fallback its siblings that read Vault do not share (Host Health says so)
    # until refresh_vault_key() finds Vault answering.
    key_source: str = "provided"
    vault_unreadable: bool = False

    def __init__(self, encryption_key: Optional[str] = None):
        """Use ``encryption_key`` (a base64 Fernet key), or resolve one with _get_or_create_key."""
        if encryption_key:
            try:
                self.key = encryption_key.encode() if isinstance(encryption_key, str) else encryption_key
                self.fernet = Fernet(self.key)
                logger.info("Initialized encryption with provided key")
            except Exception as e:
                logger.error(f"Invalid encryption key provided: {e}")
                raise EncryptionError(f"Invalid encryption key: {str(e)}")
        else:
            # Key from Vault, the environment or SECRET_KEY.
            self.key = self._get_or_create_key()
            self.fernet = Fernet(self.key)
            logger.info("Initialized encryption with generated key")
    
    def _get_or_create_key(self) -> bytes:
        """Resolve the key from Vault, then REDIS_ENCRYPTION_KEY, then a derivation of SECRET_KEY.

        Raises EncryptionError when none of them is configured.
        """
        vault_key = self._try_get_key_from_vault()
        if vault_key:
            self.key_source = "vault"
            return vault_key
        if self.vault_unreadable:
            logger.warning(
                "The Redis encryption key could not be read from Vault; this worker falls back to "
                "REDIS_ENCRYPTION_KEY or SECRET_KEY and switches to the Vault key once Vault answers."
            )
        
        env_key = os.environ.get('REDIS_ENCRYPTION_KEY')
        if env_key:
            try:
                key = env_key.encode() if isinstance(env_key, str) else env_key
                Fernet(key)  # Raises on an invalid key.
                logger.info("Using encryption key from environment")
                self.key_source = "environment"
                return key
            except Exception as e:
                logger.warning(f"Invalid REDIS_ENCRYPTION_KEY in environment: {e}")
        
        secret = os.environ.get('SECRET_KEY', '')
        if not secret:
            raise EncryptionError(
                "No encryption key configured. Set one of: "
                "VAULT_ENABLED=true (recommended), REDIS_ENCRYPTION_KEY, or SECRET_KEY. "
                "Generate SECRET_KEY with: openssl rand -hex 32"
            )
        
        # A per-deployment salt derived from SECRET_KEY avoids a fixed salt and stays
        # deterministic for the same SECRET_KEY.
        import hashlib
        salt = hashlib.sha256(f"orcastra-salt-{secret[:8]}".encode()).digest()[:16]
        
        # PBKDF2-HMAC-SHA256 with 600k iterations, the OWASP recommendation.
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=600000,
        )
        key = base64.urlsafe_b64encode(kdf.derive(secret.encode()))
        self.key_source = "derived"
        
        logger.warning(
            "Derived encryption key from SECRET_KEY. "
            "For production, store key in Vault at secret/data/orcastra/encryption-key!"
        )
        return key
    
    def _try_get_key_from_vault(self) -> Optional[bytes]:
        """The Vault key, or None when Vault is off, has none, or could not be read (recorded)."""
        key, unreadable = _read_vault_key()
        if unreadable:
            self.vault_unreadable = True
        return key

    def adopt_vault_key(self) -> bool:
        """Switch a fallback key to the Vault key, in place. True when it switched.

        Blocking: one Vault read with a (2, 3) s timeout. Values encrypted under the fallback stay
        readable, because a sibling worker may still be on it and this worker may have cached under
        it; new values use the Vault key.
        """
        key, unreadable = _read_vault_key()
        if unreadable:
            return False
        if key is None:
            # Vault answered and holds no key: the fallback is the key every worker resolves, so it
            # is no longer out of step.
            self.vault_unreadable = False
            return False
        previous = self.fernet
        older = list(previous._fernets) if isinstance(previous, MultiFernet) else [previous]
        # important: one attribute swap, so a concurrent encrypt or decrypt sees the old or the new
        # object, never a half-built one; the old token still decrypts under either.
        self.fernet = MultiFernet([Fernet(key), *older])
        self.key = key
        was = self.key_source
        self.key_source = "vault"
        self.vault_unreadable = False
        logger.info(
            "The Redis encryption key now comes from Vault (was %s); values cached under the "
            "previous key stay readable.", was,
        )
        return True

    def encrypt(self, data: str) -> str:
        if not data:
            return data
        
        try:
            if isinstance(data, str):
                data = data.encode('utf-8')
            
            encrypted = self.fernet.encrypt(data)
            return base64.urlsafe_b64encode(encrypted).decode('utf-8')
        except Exception as e:
            logger.error(f"Encryption failed: {e}")
            raise EncryptionError(f"Failed to encrypt data: {str(e)}")
    
    def decrypt(self, encrypted_data: str) -> str:
        if not encrypted_data:
            return encrypted_data
        
        try:
            encrypted_bytes = base64.urlsafe_b64decode(encrypted_data.encode('utf-8'))
            
            decrypted = self.fernet.decrypt(encrypted_bytes)
            return decrypted.decode('utf-8')
        except InvalidToken:
            logger.error("Decryption failed: Invalid token or wrong key")
            raise EncryptionError("Failed to decrypt data: Invalid token or wrong encryption key")
        except Exception as e:
            logger.error(f"Decryption failed: {e}")
            raise EncryptionError(f"Failed to decrypt data: {str(e)}")
    
    @staticmethod
    def looks_encrypted(data: Any) -> bool:
        """True when ``data`` has this module's envelope (a Fernet token, base64 again), under any key.

        Every token begins with the version byte 0x80, which base64 renders as "gAAAAA" and the outer
        base64 as "Z0FBQUFB". A plain value never starts that way in practice.
        """
        return isinstance(data, str) and data.startswith(_ENVELOPE_PREFIX)

    def is_encrypted(self, data: str) -> bool:
        """True when ``data`` decrypts with this key."""
        if not data or not isinstance(data, str):
            return False
        
        try:
            encrypted_bytes = base64.urlsafe_b64decode(data.encode('utf-8'))
            self.fernet.decrypt(encrypted_bytes)
            return True
        except:
            return False
    
    def rotate_key(self, new_key: str) -> 'DataEncryption':
        """A new instance with ``new_key``, for re-encrypting data under a rotated key."""
        return DataEncryption(encryption_key=new_key)
    
    @staticmethod
    def generate_key() -> str:
        """Generate a new Fernet key."""
        key = Fernet.generate_key()
        return key.decode('utf-8')


_encryption_instance: Optional[DataEncryption] = None


def encryption_state() -> Optional[dict]:
    """{"key_source", "vault_unreadable"} of this worker's key, or None before first use."""
    if _encryption_instance is None:
        return None
    return {"key_source": _encryption_instance.key_source, "vault_unreadable": _encryption_instance.vault_unreadable}


def get_encryption() -> DataEncryption:
    """The process-wide DataEncryption, created on first use."""
    global _encryption_instance
    if _encryption_instance is None:
        _encryption_instance = DataEncryption()
    return _encryption_instance


_refresh_lock = threading.Lock()
_last_refresh = float("-inf")


def refresh_vault_key(*, force: bool = False) -> bool:
    """Move a worker that fell back while Vault could not be read onto the Vault key. True when it did.

    A no-op before the key is first used and for a worker that already read Vault. Otherwise one
    Vault read, at most every REFRESH_INTERVAL_SECONDS unless `force` (right after an unseal).
    Blocking: call it from a worker thread, never on the event loop.
    """
    global _last_refresh
    instance = _encryption_instance
    if instance is None or not instance.vault_unreadable or instance.key_source == "vault":
        return False
    with _refresh_lock:
        if not instance.vault_unreadable:
            return False  # another thread switched it while this one waited
        if not force:
            now = time.monotonic()
            if now - _last_refresh < REFRESH_INTERVAL_SECONDS:
                return False
            # A forced attempt (right after an unseal, Vault possibly still finishing its own
            # setup) leaves the interval alone, so a miss there never delays the next sweep's try.
            _last_refresh = now
        return instance.adopt_vault_key()


def encrypt_sensitive_data(data: Any, field_name: str = "") -> Any:
    """Encrypt ``data`` when ``field_name`` looks sensitive; otherwise return it unchanged."""
    sensitive_patterns = [
        'password', 'token', 'secret', 'key', 'cert', 'certificate',
        'credential', 'auth', 'private', 'trust_password'
    ]
    
    is_sensitive = any(pattern in field_name.lower() for pattern in sensitive_patterns)
    
    if is_sensitive and isinstance(data, str) and data:
        try:
            encryption = get_encryption()
            return encryption.encrypt(data)
        except EncryptionError as e:
            logger.error(f"Failed to encrypt sensitive field {field_name}: {e}")
            return data  # Return original if encryption fails
    
    return data


def decrypt_sensitive_data(data: Any, field_name: str = "") -> Any:
    """Decrypt ``data`` when ``field_name`` looks sensitive and the value is encrypted."""
    sensitive_patterns = [
        'password', 'token', 'secret', 'key', 'cert', 'certificate',
        'credential', 'auth', 'private', 'trust_password'
    ]
    
    is_sensitive = any(pattern in field_name.lower() for pattern in sensitive_patterns)
    
    if is_sensitive and isinstance(data, str) and data:
        try:
            encryption = get_encryption()
            if encryption.is_encrypted(data):
                return encryption.decrypt(data)
        except EncryptionError as e:
            logger.warning(f"Failed to decrypt field {field_name}: {e}")
            return data  # Return original if decryption fails
    
    return data
