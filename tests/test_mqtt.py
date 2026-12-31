import json
from unittest import mock

from helpers import BridgeTestCase, device_config
import main


class MqttTest(BridgeTestCase):
    config = {"auth_token": "OK", "devices": [device_config()]}

    def setUp(self):
        super().setUp()
        self.client = mock.Mock()
        self.bridge = main.MqttBridge(self.api, self.client)
        self.device.take_pending()

    def published(self):
        return {c.args[0]: (c.kwargs.get("payload") if "payload" in c.kwargs else c.args[1]) for c in self.client.publish.call_args_list}

    def command(self, topic, payload):
        self.bridge.on_message(self.client, None, mock.Mock(topic=topic, payload=payload))

    def test_last_will_marks_the_bridge_offline(self):
        self.client.will_set.assert_called_once_with("apcbridge/status", "offline", retain=True)

    def test_connect_announces_only_switches_with_availability(self):
        self.device.online = True
        self.bridge.on_connect(self.client, None, None, mock.Mock(is_failure=False), None)
        published = self.published()
        self.assertEqual(published["apcbridge/status"], "online")
        self.assertEqual(published["apcbridge/D0/availability"], "online")
        configs = sorted(t for t in published if t.endswith("/config"))
        self.assertEqual(configs, ["homeassistant/switch/D0-usb1/config", "homeassistant/switch/D0-usb2/config"])
        config = json.loads(published["homeassistant/switch/D0-usb1/config"])
        self.assertEqual(config["command_topic"], "homeassistant/switch/D0-usb1/set")
        self.assertEqual([a["topic"] for a in config["availability"]], ["apcbridge/status", "apcbridge/D0/availability"])
        self.assertEqual(config["availability_mode"], "all")
        self.assertEqual(config["unique_id"], "D0-usb1")
        subscribed = sorted(c.args[0] for c in self.client.subscribe.call_args_list)
        self.assertEqual(subscribed, ["homeassistant/switch/D0-usb1/set", "homeassistant/switch/D0-usb2/set"])

    def test_refused_connection_announces_nothing(self):
        self.bridge.on_connect(self.client, None, None, mock.Mock(is_failure=True), None)
        self.client.publish.assert_not_called()

    def test_command_is_queued_and_status_published_at_once(self):
        self.command("homeassistant/switch/D0-usb1/set", b"on")
        self.assertEqual(self.device.data_pending["properties"][0]["property"]["value"], 1)
        self.assertEqual(self.published(), {"homeassistant/switch/D0-usb1/status": "on"})
        self.command("homeassistant/switch/D0-usb1/set", b"OFF\n")
        self.assertEqual(self.device.data_pending["properties"][0]["property"]["value"], 0)

    def test_invalid_commands_are_ignored(self):
        for topic, payload in [
            ("homeassistant/switch/NOPE-usb1/set", b"on"),      # unknown device
            ("homeassistant/switch/D0-nope/set", b"on"),        # unknown property
            ("homeassistant/switch/D0-power/set", b"on"),       # not a switch
            ("homeassistant/switch/D0-usb1/set", b"maybe"),     # bad payload
            ("homeassistant/switch/D0-usb1/set", b"\xff\xfe"),  # not text
            ("homeassistant/switch/D0/set", b"on"),             # no property
            ("something/else", b"on"),                          # unexpected topic
        ]:
            self.command(topic, payload)
        self.assertEqual(self.device.data_pending, {})
        self.client.publish.assert_not_called()

    def test_device_report_updates_the_status(self):
        self.api.on_device_update(self.device, {"seq_no": 3, "data": {"name": "usb2", "value": 1}})
        self.api.on_device_update(self.device, {"seq_no": 4, "data": {"name": "usb1", "value": 0}})
        self.assertEqual(self.published(), {"homeassistant/switch/D0-usb2/status": "on", "homeassistant/switch/D0-usb1/status": "off"})

    def test_unexpected_device_reports_are_ignored(self):
        for update in [{}, {"data": None}, {"data": {"name": "usb1"}}, {"data": {"name": "power", "value": 3.2}}, "text"]:
            self.api.on_device_update(self.device, update)
        self.client.publish.assert_not_called()

    def test_availability_changes_are_published(self):
        self.device.set_online(False)
        self.device.set_online(False)
        self.device.set_online(True)
        calls = [(c.args[0], c.args[1]) for c in self.client.publish.call_args_list]
        self.assertEqual(calls, [("apcbridge/D0/availability", "offline"), ("apcbridge/D0/availability", "online")])
