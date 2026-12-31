"""Talks to the real local HTTP server the way the APC device does."""
import json
from base64 import b64decode, b64encode

import requests

from helpers import BridgeTestCase, device_config
from APCEncryption import APCEncryption


class FakeDevice:
    def __init__(self, base_url, key_id=1, lanip_key="secret-key"):
        self.base_url, self.key_id, self.lanip_key = base_url, key_id, lanip_key
        self.crypt = None

    def key_exchange(self):
        rnd1, time1 = "devRandom1234567", 123456
        r = requests.post(self.base_url + "/local_lan/key_exchange.json", json={"key_exchange": {"ver": 1, "random_1": rnd1, "time_1": time1, "proto": 1, "key_id": self.key_id}})
        if r.status_code == 200:
            body = r.json()
            # Same derivation as the bridge with both sides swapped.
            self.crypt = APCEncryption(body["random_2"], rnd1, body["time_2"], time1, self.lanip_key)
        return r

    def fetch_commands(self):
        r = requests.get(self.base_url + "/local_lan/commands.json")
        if r.status_code != 200:
            return r.status_code
        body = r.json()
        dec = self.crypt.decryptAndVerify(b64decode(body["enc"]), b64decode(body["sign"]))
        return json.loads(dec.rstrip(b"\x00"))

    def post_datapoint(self, name, value, query=""):
        data = json.dumps({"seq_no": 1, "data": {"name": name, "value": value}}).encode()
        enc, sign = self.crypt.encryptAndSign(data)
        return requests.post(self.base_url + "/local_lan/property/datapoint.json" + query, json={"enc": b64encode(enc).decode(), "sign": b64encode(sign).decode()})


class HttpTest(BridgeTestCase):
    config = {"auth_token": "OK", "devices": [device_config(lan_ip="127.0.0.1")]}

    def setUp(self):
        super().setUp()
        self.fake = FakeDevice("http://127.0.0.1:%d" % self.api.server.server_address[1])

    def test_command_reaches_the_device_and_marks_it_online(self):
        self.device.set_property("usb1", 1)
        self.assertEqual(self.fake.key_exchange().status_code, 200)
        commands = self.fake.fetch_commands()
        self.assertEqual(commands["seq_no"], 1)
        self.assertEqual(commands["data"]["properties"][0]["property"]["name"], "usb1")
        self.assertEqual(commands["data"]["properties"][0]["property"]["value"], 1)
        self.assertTrue(self.device.online)
        self.assertEqual(self.fake.fetch_commands()["seq_no"], 2)

    def test_fetch_tells_the_waiting_ping(self):
        self.device.fetched.clear()
        self.fake.key_exchange()
        self.assertFalse(self.device.fetched.is_set())
        self.fake.fetch_commands()
        self.assertTrue(self.device.fetched.is_set())

    def test_device_report_reaches_the_callback(self):
        updates = []
        self.api.on_device_update = lambda device, update: updates.append(update["data"])
        self.fake.key_exchange()
        r = self.fake.post_datapoint("usb1", 1, "?cmd_id=7&status=200")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(updates, [{"name": "usb1", "value": 1}])
        self.assertEqual(self.device.get_property("usb1").property["value"], 1)

    def test_fetch_before_key_exchange_is_refused_without_crashing(self):
        self.assertEqual(self.fake.fetch_commands(), 500)
        self.assertEqual(self.fake.key_exchange().status_code, 200)
        self.assertIn("data", self.fake.fetch_commands())

    def test_unknown_key_id_and_unknown_path(self):
        self.fake.key_id = 999
        self.assertEqual(self.fake.key_exchange().status_code, 500)
        self.assertEqual(requests.get(self.fake.base_url + "/nope").status_code, 400)

    def test_garbage_datapoint_does_not_reach_the_callback(self):
        updates = []
        self.api.on_device_update = lambda device, update: updates.append(update)
        self.fake.key_exchange()
        r = requests.post(self.fake.base_url + "/local_lan/property/datapoint.json", json={"enc": b64encode(b"x" * 16).decode(), "sign": ""})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(updates, [])
        self.assertIn("data", self.fake.fetch_commands())  # server still alive
