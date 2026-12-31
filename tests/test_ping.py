import os
import threading
import time
from unittest import mock

import requests

from helpers import BridgeTestCase, apcapi, device_config, response

DOWN = requests.exceptions.ConnectionError("down")


def moved_to(new_ips):
    """Fake network: devices only answer at the new IPs, the cloud knows them."""
    def post(url, **kwargs):
        if "refresh_token.json" in url:
            if kwargs["json"]["user"]["refresh_token"] == "R1":
                return response(200, {"access_token": "NEW", "refresh_token": "R2"})
            return response(401, {"error": "bad token"})
        if "sign_in.json" in url:
            return response(200, {"access_token": "LOGIN", "refresh_token": "R3"})
        if any(ip in url for ip in new_ips.values()):
            return response(202)
        raise DOWN

    def get(url, headers, **kwargs):
        if headers["authorization"] != "auth_token OK" and headers["authorization"] not in ("auth_token NEW", "auth_token LOGIN"):
            return response(401, {"error": "expired"})
        return response(200, [{"device": {"dsn": dsn, "lan_ip": ip}} for dsn, ip in new_ips.items()])

    return post, get


class PingCase(BridgeTestCase):
    def ping(self, post, get, env=None):
        with mock.patch.object(apcapi.requests, "post", side_effect=post) as p, \
             mock.patch.object(apcapi.requests, "get", side_effect=get) as g, \
             mock.patch.dict(os.environ, env or {}, clear=False):
            self.device.ping()
        self.local_posts = [c.args[0] for c in p.call_args_list if "local_reg" in c.args[0]]
        self.timeouts = {c.kwargs.get("timeout") for c in p.call_args_list if "local_reg" in c.args[0]}
        self.cloud_gets = g.call_count


class PingTest(PingCase):
    def test_answering_device_needs_one_request_and_no_cloud(self):
        self.ping(lambda *a, **k: response(202), None)
        self.assertEqual(self.local_posts, ["http://192.168.1.50/local_reg.json"])
        self.assertEqual(self.timeouts, {apcapi.PING_TIMEOUT})
        self.assertEqual(self.cloud_gets, 0)
        self.assertTrue(self.device.online)

    def test_moved_device_is_found_through_the_cloud_and_saved(self):
        self.ping(*moved_to({"D0": "192.168.1.77"}))
        self.assertEqual(self.local_posts, ["http://192.168.1.50/local_reg.json"] * 3 + ["http://192.168.1.77/local_reg.json"])
        self.assertTrue(self.device.online)
        saved = self.saved_config()
        self.assertEqual(saved["devices"][0]["lan_ip"], "192.168.1.77")
        self.assertEqual(saved["mqtt"], {"ip": "x"})
        self.assertFalse(os.path.exists("config.json.tmp"))

    def test_read_timeouts_are_retried(self):
        slow = requests.exceptions.ReadTimeout("slow")
        self.ping(lambda *a, **k: (_ for _ in ()).throw(slow), lambda *a, **k: response(200, []))
        self.assertEqual(len(self.local_posts), 3)

    def test_unreachable_device_goes_offline_and_cloud_is_asked_once(self):
        changes = []
        self.api.on_device_availability = lambda device, online: changes.append(online)
        post = lambda *a, **k: (_ for _ in ()).throw(DOWN)
        get = lambda *a, **k: response(200, [{"device": {"dsn": "D0", "lan_ip": "192.168.1.50"}}])
        total_gets = 0
        for _ in range(3):
            self.ping(post, get)
            total_gets += self.cloud_gets
        self.assertEqual(total_gets, 1)   # cooldown
        self.assertEqual(changes, [False])  # reported once, not on every cycle
        self.assertFalse(self.device.online)

    def test_device_coming_back_is_reported(self):
        changes = []
        self.api.on_device_availability = lambda device, online: changes.append(online)
        self.ping(lambda *a, **k: (_ for _ in ()).throw(DOWN), lambda *a, **k: response(200, []))
        self.ping(lambda *a, **k: response(202), None)
        self.assertEqual(changes, [False, True])


class OneSessionAtATimeTest(PingCase):
    def test_ping_waits_for_the_device_to_fetch_before_returning(self):
        fetch_after, gap = 0.3, 0.2

        def post(*args, **kwargs):
            threading.Timer(fetch_after, self.device.fetched.set).start()
            return response(202)

        with mock.patch.object(apcapi, "FETCH_WAIT", 5), mock.patch.object(apcapi, "SESSION_GAP", gap):
            started = time.monotonic()
            self.ping(post, None)
            elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, fetch_after + gap - 0.05)
        self.assertLess(elapsed, 2)

    def test_ping_gives_up_waiting_if_the_device_never_fetches(self):
        with mock.patch.object(apcapi, "FETCH_WAIT", 0.2), mock.patch.object(apcapi, "SESSION_GAP", 5):
            started = time.monotonic()
            self.ping(lambda *a, **k: response(202), None)
            elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 0.2)
        self.assertLess(elapsed, 2)

    def test_a_fetch_from_an_earlier_session_does_not_count(self):
        self.device.fetched.set()
        with mock.patch.object(apcapi, "FETCH_WAIT", 0.2):
            started = time.monotonic()
            self.ping(lambda *a, **k: response(202), None)
        self.assertGreaterEqual(time.monotonic() - started, 0.2)


class ExpiredTokenTest(PingCase):
    config = {"auth_token": "OLD", "refresh_token": "R1", "devices": [device_config()]}

    def test_token_is_renewed_with_the_refresh_token(self):
        self.ping(*moved_to({"D0": "192.168.1.77"}))
        saved = self.saved_config()
        self.assertEqual((saved["auth_token"], saved["refresh_token"]), ("NEW", "R2"))
        self.assertEqual(saved["devices"][0]["lan_ip"], "192.168.1.77")


class OldConfigTest(PingCase):
    config = {"auth_token": "OLD", "devices": [device_config()]}

    def test_signs_in_again_with_the_add_on_credentials(self):
        self.ping(*moved_to({"D0": "192.168.1.77"}), env={"APC_EMAIL": "e", "APC_PASSWORD": "p"})
        saved = self.saved_config()
        self.assertEqual((saved["auth_token"], saved["refresh_token"]), ("LOGIN", "R3"))
        self.assertEqual(self.device.lan_ip, "192.168.1.77")

    def test_without_credentials_it_gives_up_quietly(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("APC_EMAIL", None)
            os.environ.pop("APC_PASSWORD", None)
            self.ping(*moved_to({"D0": "192.168.1.77"}))
        self.assertEqual(self.device.lan_ip, "192.168.1.50")
        self.assertEqual(self.saved_config()["auth_token"], "OLD")
        self.assertFalse(self.device.online)
