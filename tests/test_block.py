import logging
import os
import tempfile
from datetime import datetime
from unittest import mock
import yaml
from blockworkr import Block
from blockworkr.block import get_list, unifi_lists, all_lists
from blockworkr.service import SVC, SVCObj
from .test_data import *


def test_block_update():
    s = SVC()
    b = Block(cfg=TEST_CONFIG, cron=False)
    b.svc = s
    b.update(background=False)
    b.unified("standard")


def test_block_get_list():
    for url in TEST_BLOCKLISTS + TEST_WHITELISTS:
        res = get_list(url)


def test_unifi_lists():
    test_data = {
        "whitelists": {
            "test1": set(["a", "c", "d", "e", "g"]),
            "test2": set(["b", "d", "e", "f"]),
        },
        "blocklists": {
            "block1": set(["d", "e", "f", "g", "x", "z"]),
            "block2": set(["d", "e", "f", "g", "y", "z"]),
        },
    }
    desired = set(["x", "y", "z"])
    whitelisted, blocklisted, unified = unifi_lists(test_data)
    assert desired == unified


def test_all_lists():
    res = all_lists(TEST_CONFIG)
    desired = set(TEST_BLOCKLISTS) | set(TEST_WHITELISTS)
    assert res == desired


def test_caching():
    with mock.patch("blockworkr.service.MemClient", new=MemMock) as mc:
        SVCObj.svc = SVC(cfg=TEST_BLOCK_MEMCACHE)
        b = Block(SVCObj.svc.cfg, cron=False)
        b.update(background=False)
        b.update(background=False)


def test_block_reloads_valid_config_and_ignores_invalid():
    fake_lists = {
        "https://example.com/block1.txt": {b"ads.example", b"tracker.example"},
        "https://example.com/white1.txt": {b"tracker.example"},
        "https://example.com/block2.txt": {b"malware.example"},
    }
    initial_cfg = {
        "frequency": 12,
        "memcached_server": False,
        "combinations": {
            "standard": {
                "whitelists": [],
                "blocklists": ["https://example.com/block1.txt"],
            }
        },
    }
    updated_cfg = {
        "frequency": 6,
        "memcached_server": False,
        "combinations": {
            "standard": {
                "whitelists": ["https://example.com/white1.txt"],
                "blocklists": ["https://example.com/block1.txt"],
            },
            "strict": {
                "blocklists": [
                    "https://example.com/block1.txt",
                    "https://example.com/block2.txt",
                ],
            },
        },
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "config.yaml")
        with open(cfg_path, "w") as f:
            yaml.safe_dump(initial_cfg, f)

        svc = SVC(config_file=cfg_path)
        b = Block(cfg=svc.cfg, cron=False)
        b.svc = svc

        with mock.patch(
            "blockworkr.block.get_list", side_effect=lambda u: fake_lists[u]
        ) as mocked_get:
            b.check_update(background=False)
            assert b.frequency == 12
            assert b.unified("standard") == {b"ads.example", b"tracker.example"}
            calls_after_init = mocked_get.call_count

            # Unchanged config before next scheduled update does not refetch
            b.check_update(background=False)
            assert mocked_get.call_count == calls_after_init

            # Invalid YAML is ignored and existing lists keep serving
            with open(cfg_path, "w") as f:
                f.write("combinations: [broken\n")
            b.check_update(background=False)
            assert mocked_get.call_count == calls_after_init
            assert b.frequency == 12
            assert b.unified("standard") == {b"ads.example", b"tracker.example"}

            # Valid config update reloads immediately and refreshes combinations
            with open(cfg_path, "w") as f:
                yaml.safe_dump(updated_cfg, f)
            b.check_update(background=False)
            assert b.frequency == 6
            assert b.unified("standard") == {b"ads.example"}
            assert b.unified("strict") == {
                b"ads.example",
                b"tracker.example",
                b"malware.example",
            }


def test_block_reschedules_when_config_reloaded_mid_update():
    v1_cfg = {
        "frequency": 24,
        "memcached_server": False,
        "combinations": {
            "standard": {
                "whitelists": [],
                "blocklists": ["https://example.com/v1.txt"],
            }
        },
    }
    v2_cfg = {
        "frequency": 24,
        "memcached_server": False,
        "combinations": {
            "standard": {
                "whitelists": [],
                "blocklists": ["https://example.com/v2.txt"],
            }
        },
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "config.yaml")
        with open(cfg_path, "w") as f:
            yaml.safe_dump(v1_cfg, f)

        svc = SVC(config_file=cfg_path)
        b = Block(cfg=svc.cfg, cron=False)
        b.svc = svc
        reloaded_during_fetch = {"done": False}

        def fake_get_list(url):
            if (
                url == "https://example.com/v1.txt"
                and not reloaded_during_fetch["done"]
            ):
                reloaded_during_fetch["done"] = True
                with open(cfg_path, "w") as f:
                    yaml.safe_dump(v2_cfg, f)
                assert b.reload_config() is True
                return {b"old.example"}
            if url == "https://example.com/v2.txt":
                return {b"new.example"}
            raise AssertionError(f"Unexpected url {url}")

        with mock.patch("blockworkr.block.get_list", side_effect=fake_get_list):
            b.update(background=False)
            # Because config changed mid-update, next update is due immediately
            assert b._ts_next_update <= datetime.utcnow()
            assert b.unified("standard") == {b"old.example"}

            b.check_update(background=False)
            assert b.unified("standard") == {b"new.example"}


class MemMock:
    def __init__(self, *args, **kwargs):
        self._cachedata = {}
        print("MemMock INIT")

    def set(self, key, value, expire=0):
        print(f"Setting {key}")
        self._cachedata[key] = value

    def get(self, key):
        cached = self._cachedata.get(key)
        if cached is not None:
            print(f"Found cache entry for {key}")

        return self._cachedata.get(key)
