"""Encrypts saved credentials (GitHub tokens, AI provider keys) at rest.

A credential must be usable again later, so it is encrypted, not hashed:
- Fernet (AES-128-CBC + HMAC-SHA256, from the `cryptography` package) with ONE key per installation. The key is
  never part of the code or the Docker image. It comes from PRAGENT_MASTER_KEY / PRAGENT_MASTER_KEY_FILE (e.g. a
  Docker secret), or from the key file `pragent.key` in the key directory, created on first start with owner-only
  permissions. The key directory is kept apart from the database (separate folder; separate Docker volume).
- Every secret is sealed together with its owner and purpose ("profile:3:github"): a blob copied into another
  user's row does not decrypt there.
- Tokens saved by older versions (Windows DPAPI, or a key file next to the database) are not carried over: they
  are wiped at upgrade (see app.py) and their users sign in with their token once more.
A SHA-256 fingerprint is stored next to each secret so equality can be checked without decrypting.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import sys
from pathlib import Path
from typing import Optional

log = logging.getLogger("pragent.vault")
KEY_FILE_NAME = "pragent.key"
_LEGACY_KEY_FILE = ".pragent_key"            # old versions kept their key next to the database
_MAGIC = b"pragent-v2\x00"


class VaultError(Exception):
    pass


def fingerprint(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def default_key_dir() -> Path:
    """Per-user folder outside the project and data folders."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "PRAgent" / "keys"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "PRAgent" / "keys"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "pragent" / "keys"


def _fernet_class():
    try:
        from cryptography.fernet import Fernet, InvalidToken
    except ImportError as exc:
        raise VaultError("Saving credentials needs the 'cryptography' package: pip install -r requirements.txt") \
            from exc
    return Fernet, InvalidToken


def _write_new_key(path: Path, key: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(str(path.parent), 0o700)
    except OSError:
        pass
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key)


class Vault:
    """`available` is False (with `problem` saying why) when no key can be loaded or created; the app then keeps
    working, but credentials can only be used for the current session."""

    def __init__(self, key_dir: Optional[Path] = None, *, master_key: Optional[str] = None,
                 master_key_file: Optional[Path] = None, legacy_dir: Optional[Path] = None):
        self.key_dir = Path(key_dir) if key_dir else default_key_dir()
        self.legacy_dir = Path(legacy_dir) if legacy_dir else None
        self.available = False
        self.problem = ""
        self.source = ""
        self.created = False          # True when this start generated a new key
        self._fernet = None
        self._invalid_token: type = Exception
        try:
            self._load(master_key, master_key_file)
            self.available = True
        except VaultError as exc:
            self.problem = str(exc)
            log.error("Credential encryption is unavailable: %s Credentials can only be used for the current "
                      "session until this is fixed.", exc)

    def _load(self, master_key: Optional[str], master_key_file: Optional[Path]) -> None:
        Fernet, InvalidToken = _fernet_class()
        self._invalid_token = InvalidToken
        if master_key:
            raw, self.source = master_key.strip().encode("ascii", "ignore"), "PRAGENT_MASTER_KEY"
        elif master_key_file:
            try:
                raw, self.source = Path(master_key_file).read_bytes().strip(), "PRAGENT_MASTER_KEY_FILE"
            except OSError as exc:
                raise VaultError(f"Cannot read the key file named by PRAGENT_MASTER_KEY_FILE ({type(exc).__name__}).")
        else:
            path = self.key_dir / KEY_FILE_NAME
            self.source = "key file"
            try:
                if path.exists():
                    raw = path.read_bytes().strip()
                else:
                    raw = Fernet.generate_key()
                    _write_new_key(path, raw)
                    self.created = True
                    log.info("Created a new encryption key for this installation in %s", self.key_dir)
            except OSError as exc:
                raise VaultError(f"Cannot read or create the encryption key in {self.key_dir} "
                                 f"({type(exc).__name__}). Check that the folder is writable, or set "
                                 "PRAGENT_KEY_DIR.")
        try:
            if len(base64.urlsafe_b64decode(raw)) != 32:
                raise ValueError
            self._fernet = Fernet(raw)
        except (ValueError, TypeError):
            raise VaultError(f"The encryption key from the {self.source} is not a valid key (expected 32 url-safe "
                             "base64-encoded bytes, as made by Fernet.generate_key()).")

    @property
    def name(self) -> str:
        return f"AES encryption, key from the {self.source}" if self.available else "unavailable"

    def encrypt(self, secret: str, context: str) -> bytes:
        if self._fernet is None:
            raise VaultError(self.problem or "Credential encryption is unavailable.")
        return self._fernet.encrypt(_MAGIC + context.encode("utf-8") + b"\x00" + secret.encode("utf-8"))

    def decrypt(self, blob: bytes, context: str) -> str:
        if self._fernet is None:
            raise VaultError(self.problem or "Credential encryption is unavailable.")
        try:
            data = self._fernet.decrypt(bytes(blob))
        except self._invalid_token as exc:
            raise VaultError("A saved credential could not be decrypted with this installation's key (the key was "
                             "replaced, or the data was copied from another installation).") from exc
        except Exception as exc:
            raise VaultError(f"A saved credential could not be decrypted ({type(exc).__name__}).") from exc
        if not data.startswith(_MAGIC):
            raise VaultError("A saved credential has an unknown format.")
        owner, sep, secret = data[len(_MAGIC):].partition(b"\x00")
        if not sep or owner.decode("utf-8", "replace") != context:
            raise VaultError("A saved credential does not belong to this account.")
        return secret.decode("utf-8")

    def retire_legacy_key(self) -> None:
        """Delete the key file older versions kept next to the database (nothing uses it any more)."""
        if self.legacy_dir is None:
            return
        path = self.legacy_dir / _LEGACY_KEY_FILE
        try:
            if path.exists():
                path.unlink()
                log.info("Removed the old encryption key file next to the database (no longer needed).")
        except OSError:
            log.warning("Could not remove the old key file %s; it is no longer needed and can be deleted.", path)
