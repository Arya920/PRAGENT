"""Protects saved GitHub tokens at rest.

A token must be usable again later (to call GitHub), so it cannot only be hashed. It is encrypted instead:
- Windows: DPAPI (CryptProtectData). Only the same Windows user on the same machine can decrypt it.
- Elsewhere: Fernet (AES + HMAC) from the `cryptography` package, with a key file readable only by the owner.
A SHA-256 fingerprint of the token is stored alongside, so profiles can be matched without decrypting.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import Optional

_ENTROPY = b"PRAgent profile token v1"


class VaultError(Exception):
    pass


def fingerprint(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


class _Dpapi:
    name = "Windows DPAPI"

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        self._ctypes = ctypes
        self._Blob = Blob
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        args = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                wintypes.DWORD, ctypes.POINTER(Blob)]
        self._protect = crypt32.CryptProtectData
        self._protect.argtypes = args
        self._protect.restype = wintypes.BOOL
        self._unprotect = crypt32.CryptUnprotectData
        self._unprotect.argtypes = [ctypes.POINTER(Blob), ctypes.POINTER(wintypes.LPWSTR)] + args[2:]
        self._unprotect.restype = wintypes.BOOL
        self._free = kernel32.LocalFree
        self._free.argtypes = [ctypes.c_void_p]
        self._free.restype = ctypes.c_void_p

    def _blob(self, data: bytes):
        ctypes = self._ctypes
        buf = ctypes.create_string_buffer(data, len(data))
        return self._Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(self, fn, data: bytes, *middle) -> bytes:
        ctypes = self._ctypes
        blob_in, _keep_in = self._blob(data)
        entropy, _keep_entropy = self._blob(_ENTROPY)
        out = self._Blob()
        if not fn(ctypes.byref(blob_in), *middle, ctypes.byref(entropy), None, None, 0x1, ctypes.byref(out)):
            raise VaultError(f"DPAPI failed (Windows error {ctypes.get_last_error()}).")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            self._free(ctypes.cast(out.pbData, ctypes.c_void_p))

    def encrypt(self, data: bytes) -> bytes:
        return self._call(self._protect, data, "PRAgent GitHub token")

    def decrypt(self, data: bytes) -> bytes:
        return self._call(self._unprotect, data, None)


class _Fernet:
    name = "Fernet key file"

    def __init__(self, key_file: Path) -> None:
        try:
            from cryptography.fernet import Fernet
        except ImportError as exc:  # pragma: no cover - only on non-Windows without the package
            raise VaultError("Saving tokens needs the 'cryptography' package on this platform: "
                             "pip install cryptography") from exc
        key_file = Path(key_file)
        if key_file.exists():
            key = key_file.read_bytes().strip()
        else:
            key_file.parent.mkdir(parents=True, exist_ok=True)
            key = Fernet.generate_key()
            fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(key)
        self._fernet = Fernet(key)

    def encrypt(self, data: bytes) -> bytes:
        return self._fernet.encrypt(data)

    def decrypt(self, data: bytes) -> bytes:
        from cryptography.fernet import InvalidToken

        try:
            return self._fernet.decrypt(data)
        except InvalidToken as exc:
            raise VaultError("The saved token could not be decrypted with this machine's key.") from exc


class Vault:
    def __init__(self, key_dir: Path, backend: Optional[str] = None):
        backend = backend or ("dpapi" if sys.platform == "win32" else "fernet")
        self._impl = _Dpapi() if backend == "dpapi" else _Fernet(Path(key_dir) / ".pragent_key")

    @property
    def name(self) -> str:
        return self._impl.name

    def encrypt(self, secret: str) -> bytes:
        return self._impl.encrypt(secret.encode("utf-8"))

    def decrypt(self, blob: bytes) -> str:
        try:
            return self._impl.decrypt(bytes(blob)).decode("utf-8")
        except VaultError:
            raise
        except Exception as exc:
            raise VaultError(f"The saved token could not be decrypted ({type(exc).__name__}).") from exc
