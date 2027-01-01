# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# fmt: on

import json
import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import aiofiles

from storage import StorageLocalFiles, _parse_dt_utc
from tests.test_infra import make_test_storage, run_async


class _FailingAiofiles:
    """Stand-in for the aiofiles module whose open() fails for scripted paths, delegating the rest to the real module."""

    def __init__(self, fail_on):
        self._fail_on = fail_on

    def open(self, path, mode="r", **kwargs):
        """Raise IOError for the scripted paths, otherwise delegate to the real aiofiles."""
        if self._fail_on(path, mode):
            raise IOError(5, "Input/output error")
        return aiofiles.open(path, mode, **kwargs)


def _test_parse_dt_utc():
    """_parse_dt_utc turns anything unparseable into None and assumes UTC for a naive stamp."""
    assert _parse_dt_utc("not a date") is None
    assert _parse_dt_utc(None) is None
    naive = _parse_dt_utc("2026-12-05T00:00:00")
    assert naive is not None and naive.tzinfo == timezone.utc, "a naive stamp should be assumed UTC: {}".format(naive)
    aware = _parse_dt_utc("2026-12-05T00:00:00+00:00")
    assert aware is not None and aware.tzinfo is not None


def _test_save_error_paths():
    """save() reports failures instead of raising: unserialisable data, a vanished cache directory,
    a naive expiry, and a metadata write that fails part-way through."""
    tmpdir = tempfile.mkdtemp()
    try:
        log_messages = []
        storage = StorageLocalFiles(tmpdir, log_messages.append)
        cache_dir = os.path.join(tmpdir, "cache")

        # Data that cannot be serialised fails the save, for both json's TypeError and yaml's YAMLError
        assert run_async(storage.save("mod", "f", object(), format="json")) is False
        assert any("Failed to serialise" in m for m in log_messages), log_messages
        log_messages.clear()
        assert run_async(storage.save("mod", "g", object(), format="yaml")) is False
        assert any("Failed to serialise" in m for m in log_messages), log_messages

        # A cache directory that vanished under the backend makes the data write fail cleanly
        shutil.rmtree(cache_dir)
        assert run_async(storage.save("mod", "f", {"a": 1})) is False
        assert any("Failed to write" in m for m in log_messages), log_messages
        os.makedirs(cache_dir)

        # A naive expiry datetime is warned about and stored timezone-aware
        log_messages.clear()
        naive_expiry = datetime.now() + timedelta(days=2)  # Relative to now, as load() below discards an expired entry
        assert run_async(storage.save("mod", "naive", {"a": 1}, format="json", expiry=naive_expiry)) is True
        assert any("Naive expiry" in m for m in log_messages), log_messages
        with open(os.path.join(cache_dir, "mod_naive.meta")) as f:
            meta = json.load(f)
        assert meta["expiry"].endswith("+00:00"), "the stored expiry should be UTC-aware: {}".format(meta["expiry"])
        assert run_async(storage.load("mod", "naive")) == {"a": 1}

        # A metadata write that fails removes the orphaned data file and reports False; when even the
        # cleanup removal fails, the failure is still reported cleanly and the orphan stays put
        log_messages.clear()
        with patch("storage.aiofiles", _FailingAiofiles(lambda path, mode: path.endswith(".meta"))):
            assert run_async(storage.save("mod", "metafail", {"a": 1})) is False
        assert any("Failed to write metadata" in m for m in log_messages), log_messages
        assert not os.path.exists(os.path.join(cache_dir, "mod_metafail.yaml")), "the orphaned data file should be removed"

        log_messages.clear()
        with patch("storage.aiofiles", _FailingAiofiles(lambda path, mode: path.endswith(".meta"))), patch("storage.os.remove", side_effect=OSError("read-only filesystem")):
            assert run_async(storage.save("mod", "stuck", {"a": 1})) is False
        assert any("Failed to write metadata" in m for m in log_messages), log_messages
        assert os.path.exists(os.path.join(cache_dir, "mod_stuck.yaml")), "an unremovable orphan should be left in place"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _test_load_error_paths():
    """load() contains every kind of unreadable entry: corrupt metadata, an unknown format in the
    metadata, a missing data file, a data path that is no longer a file, and undecodable data."""
    tmpdir = tempfile.mkdtemp()
    try:
        log_messages = []
        storage = StorageLocalFiles(tmpdir, log_messages.append)
        cache_dir = os.path.join(tmpdir, "cache")

        # Corrupt metadata: warned about, None returned
        assert run_async(storage.save("mod", "corrupt", {"a": 1}, format="json")) is True
        with open(os.path.join(cache_dir, "mod_corrupt.meta"), "w") as f:
            f.write("this is not json")
        assert run_async(storage.load("mod", "corrupt")) is None
        assert any("Failed to read metadata" in m for m in log_messages), log_messages

        # An unknown format in the metadata: warned about, falls back to yaml
        log_messages.clear()
        with open(os.path.join(cache_dir, "mod_parrot.meta"), "w") as f:
            json.dump({"format": "parrot", "expiry": None, "module": "mod", "created": datetime.now(timezone.utc).isoformat()}, f)
        with open(os.path.join(cache_dir, "mod_parrot.yaml"), "w") as f:
            f.write("a: 1\n")
        assert run_async(storage.load("mod", "parrot")) == {"a": 1}
        assert any("Unknown format" in m for m in log_messages), log_messages

        # Metadata exists but the data file does not: None returned
        os.remove(os.path.join(cache_dir, "mod_parrot.yaml"))
        assert run_async(storage.load("mod", "parrot")) is None

        # A data path replaced by a directory: the read fails as an IOError, None returned
        log_messages.clear()
        assert run_async(storage.save("mod", "dirdata", {"a": 1}, format="json")) is True
        data_path = os.path.join(cache_dir, "mod_dirdata.json")
        os.remove(data_path)
        os.makedirs(data_path)
        assert run_async(storage.load("mod", "dirdata")) is None
        assert any("Failed to read" in m for m in log_messages), log_messages

        # Data that cannot be decoded for the declared format: warned about, None returned
        log_messages.clear()
        with open(os.path.join(cache_dir, "mod_badjson.meta"), "w") as f:
            json.dump({"format": "json", "expiry": None, "module": "mod", "created": datetime.now(timezone.utc).isoformat()}, f)
        with open(os.path.join(cache_dir, "mod_badjson.json"), "w") as f:
            f.write("not json at all")
        assert run_async(storage.load("mod", "badjson")) is None
        assert any("Failed to deserialise" in m for m in log_messages), log_messages
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _test_age_error_paths():
    """age() returns None for metadata it cannot use: corrupt, missing created, or unparseable created."""
    tmpdir = tempfile.mkdtemp()
    try:
        storage = StorageLocalFiles(tmpdir, lambda msg: None)
        cache_dir = os.path.join(tmpdir, "cache")

        with open(os.path.join(cache_dir, "mod_corrupt.meta"), "w") as f:
            f.write("this is not json")
        assert run_async(storage.age("mod", "corrupt")) is None

        with open(os.path.join(cache_dir, "mod_nocreated.meta"), "w") as f:
            json.dump({"format": "yaml", "expiry": None, "module": "mod"}, f)
        assert run_async(storage.age("mod", "nocreated")) is None

        with open(os.path.join(cache_dir, "mod_badcreated.meta"), "w") as f:
            json.dump({"format": "yaml", "expiry": None, "module": "mod", "created": "garbage"}, f)
        assert run_async(storage.age("mod", "badcreated")) is None
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _test_cleanup_error_paths():
    """cleanup() survives everything it can meet in a cache directory: a missing directory, corrupt
    metadata, an unparseable expiry, an unknown stored format, and a filesystem that refuses removals."""
    tmpdir = tempfile.mkdtemp()
    try:
        log_messages = []
        storage = StorageLocalFiles(tmpdir, log_messages.append)
        cache_dir = os.path.join(tmpdir, "cache")
        now = datetime.now(timezone.utc)

        # A missing cache directory is a no-op, not a crash
        shutil.rmtree(cache_dir)
        run_async(storage.cleanup())
        os.makedirs(cache_dir)

        # Corrupt metadata and an unparseable expiry are skipped and left in place
        with open(os.path.join(cache_dir, "mod_corrupt.meta"), "w") as f:
            f.write("this is not json")
        with open(os.path.join(cache_dir, "mod_badexpiry.meta"), "w") as f:
            json.dump({"format": "yaml", "expiry": "garbage", "module": "mod", "created": now.isoformat()}, f)

        # An expired entry with an unknown stored format: the data extension falls back to yaml and is deleted
        past = (now - timedelta(hours=1)).isoformat()
        with open(os.path.join(cache_dir, "mod_expired.meta"), "w") as f:
            json.dump({"format": "parrot", "expiry": past, "module": "mod", "created": now.isoformat()}, f)
        with open(os.path.join(cache_dir, "mod_expired.yaml"), "w") as f:
            f.write("a: 1\n")

        run_async(storage.cleanup())
        assert not os.path.exists(os.path.join(cache_dir, "mod_expired.meta")), "the expired meta should be deleted"
        assert not os.path.exists(os.path.join(cache_dir, "mod_expired.yaml")), "the expired data should be deleted via the yaml fallback"
        assert os.path.exists(os.path.join(cache_dir, "mod_corrupt.meta")), "corrupt metadata should be left in place"
        assert os.path.exists(os.path.join(cache_dir, "mod_badexpiry.meta")), "an unparseable expiry should be left in place"

        # A removal that raises is warned about, not propagated: the stuck files stay
        with open(os.path.join(cache_dir, "mod_stuck.meta"), "w") as f:
            json.dump({"format": "yaml", "expiry": past, "module": "mod", "created": now.isoformat()}, f)
        with open(os.path.join(cache_dir, "mod_stuck.yaml"), "w") as f:
            f.write("b: 2\n")
        log_messages.clear()
        with patch("storage.os.remove", side_effect=OSError("read-only filesystem")):
            run_async(storage.cleanup())
        assert sum(1 for m in log_messages if "Failed to delete" in m) == 2, log_messages
        assert os.path.exists(os.path.join(cache_dir, "mod_stuck.meta")), "stuck files should remain when removal fails"
        assert os.path.exists(os.path.join(cache_dir, "mod_stuck.yaml"))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _test_debug_copy_error_paths():
    """save_debug_copy reports a failed write; delete_debug_copy survives a removal that raises."""
    tmpdir = tempfile.mkdtemp()
    try:
        log_messages = []
        storage = StorageLocalFiles(tmpdir, log_messages.append)

        # A write that fails is reported, not propagated
        with patch("storage.aiofiles", _FailingAiofiles(lambda path, mode: True)):
            assert run_async(storage.save_debug_copy("snap.yaml", "text")) is False
        assert any("Failed to write debug copy" in m for m in log_messages), log_messages

        # A removal that raises is warned about, not propagated
        debug_dir = os.path.join(tmpdir, "debug")
        os.makedirs(debug_dir, exist_ok=True)
        with open(os.path.join(debug_dir, "snap.yaml"), "w") as f:
            f.write("text")
        log_messages.clear()
        with patch("storage.os.remove", side_effect=OSError("read-only filesystem")):
            run_async(storage.delete_debug_copy("snap.yaml"))
        assert any("Failed to delete debug copy" in m for m in log_messages), log_messages
        assert os.path.exists(os.path.join(debug_dir, "snap.yaml")), "the file should remain when removal fails"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _test_fetch_cached_expired_entry():
    """An entry whose expiry has passed but whose age is fresh is treated as a miss and re-fetched."""
    tmpdir = tempfile.mkdtemp()
    try:
        storage = StorageLocalFiles(tmpdir, lambda msg: None)
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        assert run_async(storage.save("fc", "k", {"old": True}, format="json", expiry=past)) is True

        calls = {"n": 0}

        async def _fetch():
            calls["n"] += 1
            return {"new": True}

        out = run_async(storage.fetch_cached("fc", "k", _fetch, fresh_minutes=30, stale_minutes=35, format="json"))
        assert out == {"new": True}, "the expired entry should have forced a re-fetch: {}".format(out)
        assert calls["n"] == 1, "the expired entry should have forced exactly one fetch"
        assert run_async(storage.load("fc", "k")) == {"new": True}, "the re-fetched entry should be stored"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _test_component_delegates(my_predbat):
    """StorageComponent delegates age/delete_debug_copy/load_debug_copy to the backend, and its
    run() cleans up expired files on the hour."""
    tmpdir = tempfile.mkdtemp()
    try:
        storage = make_test_storage(my_predbat, tmpdir)
        assert run_async(storage.save("mod", "f", {"a": 1}, format="json")) is True
        assert run_async(storage.load("mod", "f")) == {"a": 1}
        assert run_async(storage.age("mod", "f")) is not None

        calls = {"n": 0}

        async def _fetch():
            calls["n"] += 1
            return {"fetched": True}

        assert run_async(storage.fetch_cached("fc", "k", _fetch, format="json")) == {"fetched": True}
        assert calls["n"] == 1
        assert run_async(storage.save_debug_copy("snap.yaml", "text")) is True
        assert run_async(storage.load_debug_copy("snap.yaml")) == "text"
        assert run_async(storage.delete_debug_copy("snap.yaml")) is None
        assert not os.path.exists(os.path.join(tmpdir, "debug", "snap.yaml"))

        # run() on the hour cleans up expired files; off the hour it does not
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        assert run_async(storage.save("mod", "expired", {"a": 1}, format="json", expiry=past)) is True
        assert run_async(storage.run(3600, True)) is True
        assert not os.path.exists(os.path.join(tmpdir, "cache", "mod_expired.meta")), "an on-the-hour run should clean up expired files"
        assert run_async(storage.run(1, False)) is True
        assert os.path.exists(os.path.join(tmpdir, "cache", "mod_f.meta")), "an off-the-hour run should leave the cache alone"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_storage(my_predbat=None):
    """Run all StorageLocalFiles unit tests."""
    print("--- Storage tests ---")

    tmpdir = tempfile.mkdtemp()
    try:
        log_messages = []

        def log(msg):
            log_messages.append(msg)

        storage = StorageLocalFiles(tmpdir, log)

        # 1. yaml round-trip
        data_yaml = {"key": "value", "number": 42, "nested": {"a": 1}}
        assert run_async(storage.save("mod", "yaml_file", data_yaml, format="yaml")) is True
        loaded = run_async(storage.load("mod", "yaml_file"))
        assert loaded == data_yaml, "yaml round-trip failed: {}".format(loaded)

        # 2. json round-trip
        data_json = {"json_key": "json_value", "list": [1, 2, 3]}
        assert run_async(storage.save("mod", "json_file", data_json, format="json")) is True
        loaded = run_async(storage.load("mod", "json_file"))
        assert loaded == data_json, "json round-trip failed: {}".format(loaded)

        # 3. text round-trip
        data_text = "Hello, World!\nLine two."
        assert run_async(storage.save("mod", "text_file", data_text, format="text")) is True
        loaded = run_async(storage.load("mod", "text_file"))
        assert loaded == data_text, "text round-trip failed: {}".format(loaded)

        # 4. missing file returns None
        assert run_async(storage.load("mod", "nonexistent")) is None, "missing file should return None"

        # 5. expired file returns None
        past_expiry = datetime.now(timezone.utc) - timedelta(hours=1)
        assert run_async(storage.save("mod", "expired_file", {"data": 1}, format="yaml", expiry=past_expiry)) is True
        assert run_async(storage.load("mod", "expired_file")) is None, "expired file should return None"

        # 6. not-yet-expired file loads normally
        future_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
        data_future = {"future": True}
        assert run_async(storage.save("mod", "future_file", data_future, format="yaml", expiry=future_expiry)) is True
        loaded = run_async(storage.load("mod", "future_file"))
        assert loaded == data_future, "non-expired file should load: {}".format(loaded)

        # 7. no-expiry file loads normally
        data_perm = {"permanent": True}
        assert run_async(storage.save("mod", "perm_file", data_perm, format="yaml", expiry=None)) is True
        loaded = run_async(storage.load("mod", "perm_file"))
        assert loaded == data_perm, "no-expiry file should load: {}".format(loaded)

        # 8. metadata sidecar is JSON and has expected fields
        meta_path = os.path.join(tmpdir, "cache", "mod_yaml_file.meta")
        assert os.path.exists(meta_path), "meta sidecar should exist"
        with open(meta_path, "r") as f:
            meta = json.load(f)
        assert meta["format"] == "yaml"
        assert meta["module"] == "mod"
        assert meta["expiry"] is None
        assert "created" in meta

        # 9. cleanup deletes expired files, leaves non-expired and no-expiry files
        run_async(storage.cleanup())

        cache_dir = os.path.join(tmpdir, "cache")
        assert not os.path.exists(os.path.join(cache_dir, "mod_expired_file.meta")), "expired meta should be deleted"
        assert not os.path.exists(os.path.join(cache_dir, "mod_expired_file.yaml")), "expired data should be deleted"
        assert os.path.exists(os.path.join(cache_dir, "mod_future_file.meta")), "non-expired meta should remain"
        assert os.path.exists(os.path.join(cache_dir, "mod_future_file.yaml")), "non-expired data should remain"
        assert os.path.exists(os.path.join(cache_dir, "mod_perm_file.meta")), "no-expiry meta should remain"
        assert os.path.exists(os.path.join(cache_dir, "mod_perm_file.yaml")), "no-expiry data should remain"

        # 10. unknown format falls back to yaml
        assert run_async(storage.save("mod", "bad_format", {"x": 1}, format="bad_format")) is True
        loaded = run_async(storage.load("mod", "bad_format"))
        assert loaded == {"x": 1}, "unknown format fallback to yaml should load: {}".format(loaded)

        # 11. age() returns a small positive number for a just-saved file
        assert run_async(storage.save("mod", "age_file", {"a": 1}, format="json")) is True
        age = run_async(storage.age("mod", "age_file"))
        assert age is not None, "age() should return a value for a saved file"
        assert 0.0 <= age < 1.0, "age of just-saved file should be less than 1 minute, got {}".format(age)

        # 12. age() returns None for a missing file
        assert run_async(storage.age("mod", "nonexistent_age")) is None, "age() should return None for missing file"

        # fetch_cached: miss → calls fetch_fn once, stores, returns
        calls = {"n": 0}

        async def _fetch():
            calls["n"] += 1
            return {"v": calls["n"]}

        first = run_async(storage.fetch_cached("fc", "k", _fetch, fresh_minutes=30, stale_minutes=35, format="json"))
        assert first == {"v": 1}, "fetch_cached miss should fetch: {}".format(first)
        assert calls["n"] == 1, "fetch_fn should be called exactly once on miss"

        # fetch_cached: fresh hit → does NOT call fetch_fn again
        second = run_async(storage.fetch_cached("fc", "k", _fetch, fresh_minutes=30, stale_minutes=35, format="json"))
        assert second == {"v": 1}, "fresh hit should return cached value: {}".format(second)
        assert calls["n"] == 1, "fetch_fn must not be called on a fresh hit"

        # fetch_cached: with fresh_minutes=0 every existing entry is "stale" → refresh path runs once
        calls2 = {"n": 0}

        async def _fetch2():
            calls2["n"] += 1
            return {"w": calls2["n"]}

        run_async(storage.save("fc2", "k", {"w": 0}, format="json"))
        out = run_async(storage.fetch_cached("fc2", "k", _fetch2, fresh_minutes=0, stale_minutes=999999, format="json"))
        assert out == {"w": 1}, "stale path should refresh and return fresh data: {}".format(out)
        assert calls2["n"] == 1, "stale path should call fetch_fn once"

        # fetch_cached: fetch_fn returning None on a hard miss → returns None, no crash
        async def _fetch_none():
            return None

        assert run_async(storage.fetch_cached("fc3", "missing", _fetch_none, format="json")) is None

        # fetch_cached: stale window + fetch_fn returns None → serve cached stale value
        run_async(storage.save("fc4", "k", {"w": 0}, format="json"))

        async def _fetch_none_stale():
            return None

        out = run_async(storage.fetch_cached("fc4", "k", _fetch_none_stale, fresh_minutes=0, stale_minutes=999999, format="json"))
        assert out == {"w": 0}, "stale path with None fetch should return cached stale: {}".format(out)

        # fetch_cached: stale window + fetch_fn RAISES → serve cached stale value, do not propagate
        run_async(storage.save("fc5", "k", {"w": 7}, format="json"))

        async def _fetch_raise():
            raise RuntimeError("boom")

        out = run_async(storage.fetch_cached("fc5", "k", _fetch_raise, fresh_minutes=0, stale_minutes=999999, format="json"))
        assert out == {"w": 7}, "stale path with raising fetch should return cached stale: {}".format(out)

        # fetch_cached: hard miss + fetch_fn RAISES → return None, do not propagate
        out = run_async(storage.fetch_cached("fc6", "missing", _fetch_raise, fresh_minutes=30, stale_minutes=35, format="json"))
        assert out is None, "hard miss with raising fetch should return None: {}".format(out)

        # save_debug_copy() writes a plain file straight into config_root/debug/, not cache/ (#4720)
        assert run_async(storage.save_debug_copy("predbat_debug_20260101-000000.yaml", "raw: text\n")) is True
        debug_dir = os.path.join(tmpdir, "debug")
        debug_copy_path = os.path.join(debug_dir, "predbat_debug_20260101-000000.yaml")
        assert os.path.exists(debug_copy_path), "save_debug_copy should create config_root/debug/<filename>"
        with open(debug_copy_path, "r") as f:
            assert f.read() == "raw: text\n", "debug copy should hold the text verbatim, with no format envelope"
        assert not os.path.exists(os.path.join(debug_dir, "predbat_debug_20260101-000000.meta")), "debug copy should have no metadata sidecar"

        # load_debug_copy() reads it straight back, verbatim
        assert run_async(storage.load_debug_copy("predbat_debug_20260101-000000.yaml")) == "raw: text\n"

        # load_debug_copy() on a file that was never written returns None rather than raising
        assert run_async(storage.load_debug_copy("never_written.yaml")) is None

        # delete_debug_copy() removes it; a second call on an already-missing file must not raise
        run_async(storage.delete_debug_copy("predbat_debug_20260101-000000.yaml"))
        assert not os.path.exists(debug_copy_path), "delete_debug_copy should remove the file"
        run_async(storage.delete_debug_copy("predbat_debug_20260101-000000.yaml"))
        assert run_async(storage.load_debug_copy("predbat_debug_20260101-000000.yaml")) is None, "a deleted debug copy should no longer load"

        # a path-separator-bearing filename is confined to debug/, not written outside it
        run_async(storage.save_debug_copy("../escape.yaml", "x"))
        assert os.path.exists(os.path.join(debug_dir, "escape.yaml")), "save_debug_copy should strip any directory component from filename"
        assert not os.path.exists(os.path.join(tmpdir, "escape.yaml")), "save_debug_copy must not write outside config_root/debug/"

        # Error and degenerate paths of the backend, the component delegates and the date parser
        _test_parse_dt_utc()
        _test_save_error_paths()
        _test_load_error_paths()
        _test_age_error_paths()
        _test_cleanup_error_paths()
        _test_debug_copy_error_paths()
        _test_fetch_cached_expired_entry()
        _test_component_delegates(my_predbat)

        print("All storage tests passed!")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
