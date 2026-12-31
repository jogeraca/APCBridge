import threading
import time
from unittest import mock

from helpers import BridgeTestCase, apcapi


def names_and_values(pending):
    return [(p["property"]["name"], p["property"]["value"]) for p in pending.get("properties", [])]


class QueueTest(BridgeTestCase):
    def setUp(self):
        super().setUp()
        self.device.take_pending()  # drop the state request made at startup

    def test_set_property_does_not_wait_for_the_device(self):
        with mock.patch.object(apcapi.requests, "post", side_effect=AssertionError("must not hit the network")):
            self.device.set_property("usb1", 1)
        self.assertTrue(self.device.wake.is_set())
        self.assertEqual(names_and_values(self.device.data_pending), [("usb1", 1)])

    def test_only_the_latest_value_per_property_is_kept(self):
        for name, value in [("usb1", 1), ("usb1", 1), ("usb2", 1), ("usb1", 0)]:
            self.device.set_property(name, value)
        self.assertEqual(names_and_values(self.device.take_pending()), [("usb2", 1), ("usb1", 0)])
        self.assertEqual(self.device.take_pending(), {})

    def test_no_command_is_lost_while_the_device_fetches(self):
        self.device.sync_state = False
        got, stop = [], threading.Event()

        def fetch():
            while not stop.is_set():
                got.extend(self.device.take_pending().get("properties", []))

        fetcher = threading.Thread(target=fetch)
        fetcher.start()
        last = {}
        for i in range(5000):
            name = "usb%d" % (1 + i % 2)
            self.device.set_property(name, i % 3)
            last[name] = i % 3
        stop.set()
        fetcher.join()
        got.extend(self.device.take_pending().get("properties", []))
        self.assertEqual({p["property"]["name"]: p["property"]["value"] for p in got}, last)


class StateSyncTest(BridgeTestCase):
    def test_state_is_requested_at_startup_for_switch_properties_only(self):
        cmds = self.device.take_pending()["cmds"]
        self.assertEqual([c["cmd"]["resource"] for c in cmds], ["property.json?name=usb1", "property.json?name=usb2"])
        self.assertEqual({c["cmd"]["method"] for c in cmds}, {"GET"})
        self.assertEqual(len({c["cmd"]["cmd_id"] for c in cmds}), 2)
        self.assertEqual(self.device.take_pending(), {})

    def test_commands_and_state_requests_never_travel_together(self):
        self.device.set_property("usb1", 1)
        first = self.device.take_pending()
        self.assertEqual(list(first), ["properties"])
        self.assertEqual(list(self.device.take_pending()), ["cmds"])

    def test_state_is_requested_again_after_a_command_is_delivered(self):
        self.device.take_pending()
        self.device.set_property("usb1", 1)
        self.device.wake.clear()
        with mock.patch.object(apcapi, "STATE_CONFIRM_DELAY", 0.05):
            self.device.take_pending()
        self.assertEqual(self.device.take_pending(), {})  # not yet: the device needs a moment
        self.assertTrue(self.device.wake.wait(2))
        self.assertEqual(list(self.device.take_pending()), ["cmds"])

    def test_state_sync_can_be_turned_off(self):
        self.device.sync_state = False
        self.assertEqual(self.device.take_pending(), {})
        self.device.set_property("usb1", 1)
        self.device.wake.clear()
        self.device.take_pending()
        time.sleep(0.05)
        self.assertFalse(self.device.wake.is_set())
        self.assertEqual(self.device.take_pending(), {})

    def test_reported_value_is_recorded(self):
        self.device.apply_update({"seq_no": 1, "data": {"name": "usb2", "value": 1}})
        self.assertEqual(self.device.get_property("usb2").property["value"], 1)
        self.device.apply_update({"data": "garbage"})
        self.device.apply_update({"data": {"name": "nope", "value": 1}})
