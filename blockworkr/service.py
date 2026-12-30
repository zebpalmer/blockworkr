import hashlib
import logging
import math
import os
from pathlib import Path
from threading import Lock
import yaml
from blockworkr import __version__
from pymemcache.client.base import Client as MemClient
from pymemcache import serde


def validate_config(cfg):
    """Validate a parsed configuration mapping, raising ValueError if invalid."""
    if not isinstance(cfg, dict):
        raise ValueError("Configuration root must be a YAML mapping")

    combinations = cfg.get("combinations")
    if not isinstance(combinations, dict) or not combinations:
        raise ValueError("Configuration must define a non-empty 'combinations' mapping")

    for combo_name, combo_cfg in combinations.items():
        if not isinstance(combo_name, str) or not combo_name.strip():
            raise ValueError("Combination names must be non-empty strings")
        if not isinstance(combo_cfg, dict):
            raise ValueError(f"Combination '{combo_name}' must be a mapping")
        for list_type in ("whitelists", "blocklists"):
            urls = combo_cfg.get(list_type)
            if urls is None:
                continue
            if not isinstance(urls, list) or not all(
                isinstance(url, str) and url.strip() for url in urls
            ):
                raise ValueError(
                    f"Combination '{combo_name}' '{list_type}' must be a list of URLs"
                )

    for freq_key in ("frequency", "Frequency"):
        if freq_key in cfg:
            freq = cfg[freq_key]
            if (
                isinstance(freq, bool)
                or not isinstance(freq, (int, float))
                or not math.isfinite(freq)
                or freq <= 0
            ):
                raise ValueError(f"'{freq_key}' must be a positive number")

    memcached_server = cfg.get("memcached_server")
    if memcached_server not in (None, False, "") and (
        not isinstance(memcached_server, str) or not memcached_server.strip()
    ):
        raise ValueError("'memcached_server' must be a hostname string or false")


class SVCObj:
    """
    A common object to allow access to services
    """

    svc = None


class SVC:
    def __init__(self, config_file=None, cfg=None):
        self.__version__ = __version__
        self._config_file = config_file
        self._config_digest = None
        self._last_failed_digest = None
        self._config_lock = Lock()
        if cfg:
            self.cfg = cfg
        else:
            self.cfg = self._get_config()
        self.blockr = None
        self.memcache = None
        self._init_memcache()

    def _init_memcache(self):
        if self.memcache is not None and hasattr(self.memcache, "close"):
            try:
                self.memcache.close()
            except Exception as e:
                logging.warning(f"Error closing previous memcache client: {e}")
        if self.cfg.get("memcached_server"):
            self.memcache = MemClient(
                (self.cfg["memcached_server"], 11211),
                serializer=serde.python_memcache_serializer,
                deserializer=serde.python_memcache_deserializer,
                timeout=10,
                connect_timeout=10,
            )
        else:
            self.memcache = None

    def _get_config(self):
        if not self._config_file:
            if os.environ.get("CONFIG_FILE", None):
                self._config_file = os.environ["CONFIG_FILE"]
            elif Path("/etc/blockworkr/config.yaml").is_file():
                self._config_file = "/etc/blockworkr/config.yaml"
        if self._config_file:
            with open(self._config_file, "rb") as f:
                raw = f.read()
            cfg = yaml.safe_load(raw)
            self._config_digest = hashlib.sha256(raw).digest()
        else:
            cfg = {}
            lists = ["WHITELISTS", "BLOCKLISTS"]
            for l in lists:
                # desired config method is via file.
                # but if user has simple setup, w/ one config
                # go ahead and setup a single combo entry 'unified'
                # with their desired lists
                if os.environ.get(l):
                    cfg["unified"][l.lower()] = os.environ[l].split(",")
            props = ["FREQUENCY", "DISK_CACHE"]
            for prop in props:
                if os.environ.get(prop, None):
                    cfg[prop.lower()] = os.environ[prop]
        return cfg

    def reload_config(self):
        """
        Detect changes to the external config file and reload if the YAML is valid.

        Returns True if the configuration was reloaded, False otherwise.
        """
        if not self._config_file:
            return False

        with self._config_lock:
            try:
                with open(self._config_file, "rb") as f:
                    raw = f.read()
            except OSError as e:
                logging.warning(f"Unable to read config file {self._config_file}: {e}")
                return False

            digest = hashlib.sha256(raw).digest()
            if digest == self._config_digest:
                self._last_failed_digest = None
                return False
            if digest == self._last_failed_digest:
                return False

            try:
                new_cfg = yaml.safe_load(raw)
                validate_config(new_cfg)
            except (yaml.YAMLError, ValueError) as e:
                self._last_failed_digest = digest
                logging.error(
                    f"Ignoring invalid config file {self._config_file}, "
                    f"keeping current configuration: {e}"
                )
                return False

            old_memcached = (
                self.cfg.get("memcached_server") if isinstance(self.cfg, dict) else None
            )
            self.cfg = new_cfg
            self._config_digest = digest
            self._last_failed_digest = None
            if (new_cfg.get("memcached_server") or None) != (old_memcached or None):
                self._init_memcache()
            logging.info(f"Reloaded configuration from {self._config_file}")
            return True
