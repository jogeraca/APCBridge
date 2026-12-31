import threading
from unittest import mock

from helpers import BridgeTestCase, apcapi


def names_and_values(pending):
    return [(p["property"]["name"], p["property"]["value"]) for p in pending.get("properties", [])]


class QueueTest(BridgeTestCase):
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

    def test_a_repeated_command_does_not_notify_the_device_again(self):
        # Home Assistant was seen sending every "on" twice; the second notify disturbed the device.
        self.device.set_property("usb1", 1)
        self.device.wake.clear()   # the ping loop picked it up and is notifying
        self.device.set_property("usb1", 1)
        self.assertFalse(self.device.wake.is_set())
        self.device.set_property("usb1", 0)   # a different value is a new command
        self.assertTrue(self.device.wake.is_set())

    def test_nothing_queued_means_an_empty_fetch(self):
        self.assertEqual(self.device.take_pending(), {})

    def test_no_command_is_lost_while_the_device_fetches(self):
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


class RepeatTest(BridgeTestCase):
    def deliver(self):
        with mock.patch.object(apcapi, "COMMAND_REPEAT_DELAY", 0.05):
            return names_and_values(self.device.take_pending())

    def test_each_command_is_delivered_a_second_time(self):
        self.device.set_property("usb1", 1)
        self.device.wake.clear()
        self.assertEqual(self.deliver(), [("usb1", 1)])
        self.assertTrue(self.device.wake.wait(2))   # the repeat wakes the ping loop
        self.assertEqual(self.deliver(), [("usb1", 1)])

    def test_the_repeat_is_not_repeated_again(self):
        self.device.set_property("usb1", 1)
        self.deliver()
        self.device.wake.clear()
        self.assertTrue(self.device.wake.wait(2))
        self.deliver()
        self.device.wake.clear()
        self.assertFalse(self.device.wake.wait(0.3))
        self.assertEqual(self.device.take_pending(), {})

    def test_the_repeat_carries_the_newest_value(self):
        self.device.set_property("usb1", 1)
        self.deliver()                       # "on" delivered, repeat scheduled
        self.device.set_property("usb1", 0)  # user turns it off before the repeat
        self.device._repeat_commands(["usb1"])
        self.assertEqual(names_and_values(self.device.data_pending), [("usb1", 0)])
        self.device.take_pending()
        self.device._repeat_commands(["usb1"])
        self.assertEqual(names_and_values(self.device.data_pending), [("usb1", 0)])
