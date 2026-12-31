import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

APP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "apcbridge", "rootfs", "app")
sys.path.insert(0, APP_DIR)

import APCAPI as apcapi  # noqa: E402

# No real device answers in tests: do not wait for one, and keep repeat timers out of the way.
apcapi.FETCH_WAIT = 0
apcapi.SESSION_GAP = 0
apcapi.COMMAND_REPEAT_DELAY = 3600


def prop(name, direction="input", base_type="boolean"):
    return {"property": {
        "name": name, "display_name": name.upper(), "base_type": base_type,
        "direction": direction, "read_only": direction != "input", "value": 0,
    }}


def device_config(dsn="D0", lan_ip="192.168.1.50", key_id=1):
    return {
        "name": "Surge", "dsn": dsn, "lan_ip": lan_ip, "key": 1, "lan_enabled": True,
        "properties": [prop("usb1"), prop("usb2"), prop("power", direction="output", base_type="decimal")],
        "Lanip": {"lanip": {"lanip_key": "secret-key", "lanip_key_id": key_id}},
    }


def response(status, body=None):
    r = mock.Mock(status_code=status, text=str(body))
    r.json.return_value = body
    return r


class BridgeTestCase(unittest.TestCase):
    """Runs each test in a temp dir holding its own config.json, with a real APCAPI."""

    config = None  # override to change the config.json contents

    def setUp(self):
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        config = self.config or {"auth_token": "OK", "refresh_token": "R1", "mqtt": {"ip": "x"}, "devices": [device_config()]}
        with open("config.json", "w") as f:
            json.dump(config, f)
        self.api = self.make_api()
        while self.api.server is None:
            time.sleep(0.01)
        self.device = self.api.devices[0]

    def make_api(self):
        return apcapi.APCAPI("127.0.0.1", 0)

    def tearDown(self):
        self.api.stop()
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def saved_config(self):
        with open("config.json") as f:
            return json.load(f)
