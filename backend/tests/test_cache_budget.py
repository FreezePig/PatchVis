"""Service budgets are chosen once, independently of browser settings."""
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from patchvis import config
from patchvis.infrastructure import cache


MIB = 1024 ** 2
GIB = 1024 ** 3


@pytest.mark.parametrize("mode,native,encoded", [
    ("economy", 128, 32), ("balanced", 512, 96), ("performance", 1024, 192),
])
def test_explicit_profile_and_disk_limit(monkeypatch, tmp_path, mode, native, encoded):
    monkeypatch.setenv("PATCHVIS_CACHE_MODE", mode)
    monkeypatch.setenv("PATCHVIS_DISK_CACHE_MIB", "10240")
    settings = config.Settings(data_dir=tmp_path)
    assert (settings.native_cache_bytes, settings.encoded_memory_bytes) == (native * MIB, encoded * MIB)
    assert settings.cache_bytes == 10 * GIB
    direct = config.Settings(data_dir=tmp_path, native_cache_bytes=0, encoded_memory_bytes=7, cache_bytes=9)
    assert (direct.native_cache_bytes, direct.encoded_memory_bytes, direct.cache_bytes) == (0, 7, 9)


@pytest.mark.parametrize("name,value", [
    ("PATCHVIS_CACHE_MODE", "fastest"), ("PATCHVIS_DISK_CACHE_MIB", "zero"),
    ("PATCHVIS_DISK_CACHE_MIB", "-1"), ("PATCHVIS_DISK_CACHE_MIB", "10241"),
])
def test_invalid_cache_settings_raise(monkeypatch, tmp_path, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        config.Settings(data_dir=tmp_path)


@pytest.mark.parametrize("available,native", [(0, 128), (3, 128), (4, 512), (10, 1024)])
def test_auto_uses_available_memory_without_shrinking_disk(monkeypatch, tmp_path, available, native):
    monkeypatch.delenv("PATCHVIS_CACHE_MODE", raising=False)
    monkeypatch.delenv("PATCHVIS_DISK_CACHE_MIB", raising=False)
    monkeypatch.setattr(config, "_available_memory", lambda: available * GIB)
    settings = config.Settings(data_dir=tmp_path)
    assert settings.native_cache_bytes == native * MIB
    assert settings.cache_bytes == 5 * GIB


def test_auto_falls_back_when_memory_probe_is_unavailable(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setenv("PATCHVIS_CACHE_MODE", "auto")
    settings = config.Settings(data_dir=tmp_path, encoded_memory_bytes=123)
    assert settings.native_cache_bytes == 128 * MIB
    assert settings.encoded_memory_bytes == 123


@pytest.mark.parametrize("version", [1, 2])
def test_cgroup_parent_can_be_more_restrictive_than_child(tmp_path, version):
    root = tmp_path / "cgroup"
    memory = root if version == 2 else root / "memory"
    child = memory / "service"
    child.mkdir(parents=True)
    limit, usage = ("memory.max", "memory.current") if version == 2 else (
        "memory.limit_in_bytes", "memory.usage_in_bytes")
    (memory / limit).write_text(str(5 * GIB))
    (memory / usage).write_text(str(3 * GIB))
    (child / limit).write_text("max" if version == 2 else str(2 ** 62))
    (child / usage).write_text("1")
    membership = "0::/service" if version == 2 else "5:memory:/service"
    assert config._cgroup_available(32 * GIB, root, membership) == 2 * GIB
    assert config._cgroup_available(1 * GIB, root, membership) == GIB
    (child / limit).write_text(str(512 * MIB))
    assert config._cgroup_available(32 * GIB, root, membership) == 512 * MIB - 1


def test_disk_pressure_pauses_only_persistence_and_recovers(tmp_path, monkeypatch):
    usage = Mock(side_effect=[SimpleNamespace(free=101), OSError(), SimpleNamespace(free=110)])
    monkeypatch.setattr(cache.shutil, "disk_usage", usage)
    clock = SimpleNamespace(now=50.0)
    monkeypatch.setattr(cache, "monotonic", lambda: clock.now)
    (tmp_path / "old").write_bytes(b"retained")
    store = cache.ImageCache(tmp_path, 200, disk_reserve=100)
    try:
        store.put("a", b"a")
        store.put("b", b"b")
        assert usage.call_count == 1
        assert (tmp_path / "a").exists() and not (tmp_path / "b").exists()
        assert store.peek("b") == b"b"
        clock.now += 5
        store.put("c", b"c")
        assert not (tmp_path / "c").exists() and store.peek("c") == b"c"
        clock.now += 5
        store.put("d", b"d")
        assert (tmp_path / "d").read_bytes() == b"d"
        assert store.get("old") == b"retained"
    finally:
        store.close()
