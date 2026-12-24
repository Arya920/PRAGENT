import sys

import pytest

from pragent.vault import Vault, VaultError, fingerprint

SECRET = "ghp_" + "s" * 36


@pytest.mark.parametrize("backend", ["dpapi", "fernet"])
def test_vault_round_trip_and_rejects_tampering(tmp_path, backend):
    if backend == "dpapi" and sys.platform != "win32":
        pytest.skip("DPAPI is Windows-only")
    if backend == "fernet":
        pytest.importorskip("cryptography")
    vault = Vault(tmp_path, backend=backend)
    sealed = vault.encrypt(SECRET)
    assert SECRET.encode() not in sealed and vault.decrypt(sealed) == SECRET
    with pytest.raises(VaultError):
        vault.decrypt(b"tampered" + sealed[8:])
    assert fingerprint(SECRET) == fingerprint(SECRET) != fingerprint(SECRET + "x")
