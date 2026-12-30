import logging
import os
import stat
import sys

import pytest

from pragent.redact import RedactingFilter, redact
from pragent.vault import KEY_FILE_NAME, Vault, VaultError, fingerprint

SECRET = "ghp_" + "s" * 36


def test_round_trip_is_bound_to_its_owner_and_rejects_tampering(tmp_path):
    vault = Vault(tmp_path / "keys")
    sealed = vault.encrypt(SECRET, "profile:1:github")
    assert vault.available and vault.created and SECRET.encode() not in sealed
    assert vault.decrypt(sealed, "profile:1:github") == SECRET
    with pytest.raises(VaultError, match="does not belong"):
        vault.decrypt(sealed, "profile:2:github")             # copied into another user's row
    with pytest.raises(VaultError):
        vault.decrypt(sealed[:-6] + b"AAAAAA", "profile:1:github")
    assert fingerprint(SECRET) == fingerprint(SECRET) != fingerprint(SECRET + "x")


def test_key_file_is_reused_private_and_separate_installations_cannot_read_each_other(tmp_path):
    first = Vault(tmp_path / "keys")
    sealed = first.encrypt(SECRET, "c")
    again = Vault(tmp_path / "keys")
    assert not again.created and again.decrypt(sealed, "c") == SECRET
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(tmp_path / "keys" / KEY_FILE_NAME).st_mode) == 0o600
    with pytest.raises(VaultError, match="key was replaced"):
        Vault(tmp_path / "other").decrypt(sealed, "c")


def test_master_key_from_the_environment_and_bad_keys(tmp_path):
    from cryptography.fernet import Fernet
    key = Fernet.generate_key().decode()
    vault = Vault(tmp_path / "unused", master_key=key)
    assert vault.source == "PRAGENT_MASTER_KEY" and not (tmp_path / "unused").exists()
    assert Vault(master_key=key).decrypt(vault.encrypt(SECRET, "c"), "c") == SECRET
    broken = Vault(tmp_path / "unused", master_key="not-a-key")
    assert not broken.available and "not a valid key" in broken.problem
    with pytest.raises(VaultError):
        broken.encrypt(SECRET, "c")


def test_unwritable_key_folder_leaves_the_vault_unavailable(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    vault = Vault(blocker / "keys")                          # a file where a folder should be
    assert not vault.available and "PRAGENT_KEY_DIR" in vault.problem


def test_log_redaction_masks_tokens_and_keys():
    text = redact("token ghp_" + "a" * 36 + " key fai_" + "c" * 24 + " Bearer abcdefghijklmnop12 ok")
    assert "ghp_" not in text and "fai_" not in text and "abcdefghijklmnop12" not in text and text.endswith("ok")
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "using %s", ("gsk_" + "b" * 30,), None)
    RedactingFilter().filter(record)
    assert "gsk_" not in record.getMessage()
