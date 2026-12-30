import os
import tempfile
from unittest import mock
import yaml
from blockworkr.service import SVCObj, SVC, validate_config


TEST_CONFIG = {
    "frequency": 24,
    "configz_enabled": True,
    "metricsz_enabled": True,
    "memcached_server": False,
    "combinations": {
        "standard": {
            "whitelists": ["https://zebpalmer.github.io/dns_blocklists/whitelist.txt"],
            "blocklists": [
                "https://zebpalmer.github.io/dns_blocklists/slim.txt",
                "https://zebpalmer.github.io/dns_blocklists/blocklist.txt",
                "http://example.com/404-fake.txt",
            ],
        },
        "slim": {
            "whitelists": ["https://zebpalmer.github.io/dns_blocklists/whitelist.txt"],
            "blocklists": [
                "https://zebpalmer.github.io/dns_blocklists/slim.txt",
                "https://zebpalmer.github.io/dns_blocklists/blocklist.txt",
            ],
        },
    },
}


def test_svc():
    svc = SVC(cfg=TEST_CONFIG)
    assert svc.reload_config() is False


def test_reload_config_detects_valid_change():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "config.yaml")
        with open(cfg_path, "w") as f:
            yaml.safe_dump(TEST_CONFIG, f)

        svc = SVC(config_file=cfg_path)
        assert svc.cfg["frequency"] == 24
        assert svc.reload_config() is False

        updated = dict(TEST_CONFIG)
        updated["frequency"] = 6
        updated["combinations"] = {
            "custom": {
                "whitelists": [],
                "blocklists": ["https://example.com/block.txt"],
            }
        }
        tmp_path = os.path.join(tmpdir, "config.yaml.tmp")
        with open(tmp_path, "w") as f:
            yaml.safe_dump(updated, f)
        os.replace(tmp_path, cfg_path)

        assert svc.reload_config() is True
        assert svc.cfg["frequency"] == 6
        assert list(svc.cfg["combinations"].keys()) == ["custom"]
        assert svc.reload_config() is False


def test_reload_config_ignores_invalid_yaml_and_recovers():
    invalid_payloads = [
        "combinations: [\n",
        "",
        "- not-a-mapping\n",
        "frequency: 12\n",
        "combinations: {}\n",
        "combinations:\n  standard:\n    blocklists: https://example.com/not-a-list\n",
        (
            "frequency: 0\n"
            "combinations:\n"
            "  standard:\n"
            "    blocklists:\n"
            "      - https://example.com/b.txt\n"
        ),
        (
            "frequency: true\n"
            "combinations:\n"
            "  standard:\n"
            "    blocklists:\n"
            "      - https://example.com/b.txt\n"
        ),
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "config.yaml")
        with open(cfg_path, "w") as f:
            yaml.safe_dump(TEST_CONFIG, f)

        svc = SVC(config_file=cfg_path)
        original_cfg = svc.cfg

        for payload in invalid_payloads:
            with open(cfg_path, "w") as f:
                f.write(payload)
            assert svc.reload_config() is False
            assert svc.cfg is original_cfg
            # Repeating on the same broken file stays a no-op
            assert svc.reload_config() is False

        recovered = dict(TEST_CONFIG)
        recovered["frequency"] = 12
        with open(cfg_path, "w") as f:
            yaml.safe_dump(recovered, f)

        assert svc.reload_config() is True
        assert svc.cfg["frequency"] == 12


def test_reload_config_from_env_config_file():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "config.yaml")
        with open(cfg_path, "w") as f:
            yaml.safe_dump(TEST_CONFIG, f)

        with mock.patch.dict(os.environ, {"CONFIG_FILE": cfg_path}):
            svc = SVC()
            assert svc.cfg["frequency"] == 24

            updated = dict(TEST_CONFIG, frequency=4)
            with open(cfg_path, "w") as f:
                yaml.safe_dump(updated, f)

            assert svc.reload_config() is True
            assert svc.cfg["frequency"] == 4


def test_validate_config_rejects_bad_values():
    validate_config(TEST_CONFIG)
    bad_configs = [
        None,
        dict(TEST_CONFIG, frequency=float("nan")),
        dict(TEST_CONFIG, memcached_server=123),
        dict(TEST_CONFIG, combinations={"": {"blocklists": ["https://example.com/a"]}}),
    ]
    for bad in bad_configs:
        try:
            validate_config(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for {bad!r}")


def test_reload_config_handles_missing_file():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "config.yaml")
        with open(cfg_path, "w") as f:
            yaml.safe_dump(TEST_CONFIG, f)

        svc = SVC(config_file=cfg_path)
        original_cfg = svc.cfg

        os.remove(cfg_path)
        assert svc.reload_config() is False
        assert svc.cfg is original_cfg

        updated = dict(TEST_CONFIG)
        updated["frequency"] = 8
        with open(cfg_path, "w") as f:
            yaml.safe_dump(updated, f)

        assert svc.reload_config() is True
        assert svc.cfg["frequency"] == 8


def test_reload_config_updates_memcache_client():
    closed = []

    class DummyMemClient:
        def __init__(self, server, **kwargs):
            self.server = server

        def close(self):
            closed.append(self.server)

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "config.yaml")
        with open(cfg_path, "w") as f:
            yaml.safe_dump(TEST_CONFIG, f)

        with mock.patch("blockworkr.service.MemClient", new=DummyMemClient):
            svc = SVC(config_file=cfg_path)
            assert svc.memcache is None

            with_mc = dict(TEST_CONFIG, memcached_server="memcached-1")
            with open(cfg_path, "w") as f:
                yaml.safe_dump(with_mc, f)
            assert svc.reload_config() is True
            assert svc.memcache.server == ("memcached-1", 11211)

            without_mc = dict(TEST_CONFIG, memcached_server=False)
            with open(cfg_path, "w") as f:
                yaml.safe_dump(without_mc, f)
            assert svc.reload_config() is True
            assert svc.memcache is None
            assert closed == [("memcached-1", 11211)]
