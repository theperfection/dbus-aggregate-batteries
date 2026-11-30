# -*- coding: utf-8 -*-
"""Helpers to load the driver and its settings without a GX device, D-Bus services or /data."""

import importlib.util
import os
import shutil
import sys
import tempfile
from unittest import mock

REPO_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# minimal valid user config: the defaults (-1) are rejected by settings.py on purpose
BASE_USER_CONFIG = {
    "NR_OF_BATTERIES": "2",
    "NR_OF_CELLS_PER_BATTERY": "4",
    "NR_OF_MPPTS": "0",
}


def load_settings(user_config=None):
    """
    Load settings.py with config.default.ini and a synthetic config.ini from a temporary directory.

    :param user_config: Options written to config.ini, in addition to BASE_USER_CONFIG
    :return: The settings module
    :raises SystemExit: If settings.py rejects the config
    """
    options = dict(BASE_USER_CONFIG)
    options.update(user_config or {})
    tmp_dir = tempfile.mkdtemp(prefix="aggregate-settings-")
    try:
        shutil.copy(os.path.join(REPO_DIR, "settings.py"), tmp_dir)
        shutil.copy(os.path.join(REPO_DIR, "config.default.ini"), tmp_dir)
        with open(os.path.join(tmp_dir, "config.ini"), "w") as f:
            f.write("[DEFAULT]\n")
            for key, value in options.items():
                f.write("%s = %s\n" % (key, value))
        spec = importlib.util.spec_from_file_location("settings_under_test", os.path.join(tmp_dir, "settings.py"))
        module = importlib.util.module_from_spec(spec)
        # settings.py waits 60 s before exiting on config errors
        with mock.patch("time.sleep"):
            spec.loader.exec_module(module)
        return module
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def load_driver(settings_module):
    """
    Load dbus-aggregate-batteries.py with the given settings module.

    :param settings_module: Module returned by load_settings()
    :return: The driver module
    """
    sys.modules["settings"] = settings_module
    if REPO_DIR not in sys.path:
        sys.path.insert(0, REPO_DIR)
    spec = importlib.util.spec_from_file_location("dbus_aggregate_batteries_under_test", os.path.join(REPO_DIR, "dbus-aggregate-batteries.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
