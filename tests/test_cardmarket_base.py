import os
from pathlib import Path

import pytest

from mtg.deck.scrapers.cardmarket_base import (
    chrome_profile_in_use,
    copy_chrome_profile,
    reset_chrome_profile,
)


def _make_profile(root: Path) -> Path:
    profile = root / "Chrome"
    (profile / "Default").mkdir(parents=True)
    (profile / "Default" / "Preferences").write_text("dark", encoding="utf-8")
    (profile / "Local State").write_text("state", encoding="utf-8")
    (profile / "Default" / "Cache").mkdir()
    (profile / "Default" / "Cache" / "blob").write_text("junk", encoding="utf-8")
    os.symlink("host-999999", profile / "SingletonLock")
    return profile


def test_copy_profile_keeps_state_but_skips_caches_and_locks(tmp_path):
    source = _make_profile(tmp_path / "src")
    dest = tmp_path / "dest" / "profile"
    copy_chrome_profile(source, dest)
    assert (dest / "Default" / "Preferences").read_text(encoding="utf-8") == "dark"
    assert (dest / "Local State").exists()
    assert not (dest / "Default" / "Cache").exists()
    assert not (dest / "SingletonLock").exists()


def test_copy_profile_refuses_to_overwrite(tmp_path):
    source = _make_profile(tmp_path / "src")
    dest = tmp_path / "dest"
    copy_chrome_profile(source, dest)
    with pytest.raises(RuntimeError, match="already exists"):
        copy_chrome_profile(source, dest)


def test_reset_profile_removes_directory(tmp_path):
    profile = _make_profile(tmp_path / "profile")
    assert reset_chrome_profile(profile) is True
    assert not profile.exists()
    assert reset_chrome_profile(profile) is False


def test_profile_in_use_detects_live_lock(tmp_path):
    profile = _make_profile(tmp_path / "profile")
    os.remove(profile / "SingletonLock")
    os.symlink(f"host-{os.getpid()}", profile / "SingletonLock")
    assert chrome_profile_in_use(profile) is True
