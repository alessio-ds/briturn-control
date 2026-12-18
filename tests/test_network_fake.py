"""Transport tests against an in-process fake bulb (no physical bulbs needed).

These cover the TCP exchange, retry/error paths, state decoding, write frame
ordering, discovery wiring and MAC/route helpers.  The real-bulb tests are in
test_live.py and are skipped unless BRITURN_LIVE=1.
"""

from __future__ import annotations

import socket
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import briturn  # noqa: E402
from fake_bulb import SHORT_REPLY, FakeBulb  # noqa: E402


def closed_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class FakeBulbTransportTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBulb()
        self.fake.start()
        self.addCleanup(self.fake.stop)

    def state(self):
        return briturn.query_state("127.0.0.1", timeout=1.0, port=self.fake.port)

    def wait_for_frames(self, count: int, timeout: float = 2.0) -> list[bytes]:
        """Writes are unacknowledged, so wait until the fake processed them."""
        deadline = time.monotonic() + timeout
        while len(self.fake.frames) < count:
            if time.monotonic() > deadline:
                self.fail(f"expected {count} frames, got {self.fake.frames!r}")
            time.sleep(0.01)
        return list(self.fake.frames)

    def test_query_state_round_trip(self):
        state = self.state()
        self.assertTrue(state.is_on)
        self.assertEqual(state.mode, "white")
        self.assertEqual((state.ww, state.cw), (6, 249))
        self.assertEqual(self.fake.queries, 1)
        self.assertEqual(self.fake.bad_frames, 0)
        self.assertEqual(self.fake.frames, [briturn.query_frame()])

    def test_query_retries_once_after_short_reply(self):
        self.fake.bad_queries = 1
        self.fake.bad_reply = SHORT_REPLY
        state = self.state()
        self.assertEqual((state.ww, state.cw), (6, 249))
        self.assertEqual(self.fake.queries, 2)

    def test_query_retries_once_after_empty_reply(self):
        self.fake.bad_queries = 1
        self.fake.bad_reply = b""
        state = self.state()
        self.assertEqual((state.ww, state.cw), (6, 249))
        self.assertEqual(self.fake.queries, 2)

    def test_query_raises_after_two_bad_replies(self):
        self.fake.bad_queries = 2
        self.fake.bad_reply = SHORT_REPLY
        with self.assertRaises(briturn.BriturnError) as ctx:
            self.state()
        self.assertIn("unexpected state reply", str(ctx.exception))
        self.assertIn(SHORT_REPLY.hex(" "), str(ctx.exception))
        self.assertEqual(self.fake.queries, 2)

    def test_query_timeout_retries_once(self):
        self.fake.reply_delay = 1.0
        started = time.monotonic()
        with self.assertRaises(briturn.BriturnError) as ctx:
            briturn.query_state("127.0.0.1", timeout=0.25, port=self.fake.port)
        elapsed = time.monotonic() - started
        self.assertIn("timed out", str(ctx.exception).lower())
        self.assertEqual(self.fake.queries, 2)
        self.assertGreaterEqual(elapsed, 0.5)

    def test_set_rgb_sends_rgb_then_power_on(self):
        briturn.set_rgb("127.0.0.1", 12, 34, 56, timeout=1.0, port=self.fake.port)
        self.assertEqual(
            self.wait_for_frames(2),
            [briturn.rgb_frame(12, 34, 56), briturn.power_frame(True)],
        )
        state = self.state()
        self.assertTrue(state.is_on)
        self.assertEqual(state.mode, "rgb")
        self.assertEqual(state.rgb, (12, 34, 56))
        self.assertEqual((state.ww, state.cw), (0, 0))

    def test_set_cct_sends_cct_then_power_on(self):
        briturn.set_cct("127.0.0.1", 120, 40, timeout=1.0, port=self.fake.port)
        self.assertEqual(
            self.wait_for_frames(2),
            [briturn.cct_frame(120, 40), briturn.power_frame(True)],
        )
        state = self.state()
        self.assertTrue(state.is_on)
        self.assertEqual(state.mode, "white")
        self.assertEqual((state.ww, state.cw), (120, 40))
        self.assertEqual(state.rgb, (0, 0, 0))

    def test_set_power_off_and_on_reports_remembered_colour(self):
        briturn.set_rgb("127.0.0.1", 255, 80, 0, timeout=1.0, port=self.fake.port)
        self.wait_for_frames(2)
        briturn.set_power("127.0.0.1", False, timeout=1.0, port=self.fake.port)
        self.wait_for_frames(3)
        off = self.state()
        self.assertFalse(off.is_on)
        self.assertEqual(off.mode, "rgb")
        self.assertEqual(off.rgb, (255, 80, 0))

        briturn.set_power("127.0.0.1", True, timeout=1.0, port=self.fake.port)
        self.wait_for_frames(4)
        on = self.state()
        self.assertTrue(on.is_on)
        self.assertEqual(on.rgb, (255, 80, 0))

    def test_write_frames_are_valid(self):
        briturn.set_power("127.0.0.1", True, timeout=1.0, port=self.fake.port)
        briturn.set_rgb("127.0.0.1", 1, 2, 3, timeout=1.0, port=self.fake.port)
        briturn.set_cct("127.0.0.1", 10, 20, timeout=1.0, port=self.fake.port)
        frames = self.wait_for_frames(5)
        self.assertEqual(self.fake.bad_frames, 0)
        for frame in frames:
            self.assertEqual(frame[-1], briturn.checksum(frame[:-1]))


class DiscoveryAndHelpersTests(unittest.TestCase):
    def test_discover_finds_fake_bulb_and_uses_mac_lookup(self):
        fake = FakeBulb(on=True, mode="rgb", rgb=(255, 80, 0))
        fake.start()
        self.addCleanup(fake.stop)
        with mock.patch.object(
            briturn, "lookup_mac", return_value="08:65:f0:37:e5:2f"
        ):
            bulbs = briturn.discover_bulbs("127.0.0.1/32", scan_timeout=1.0, port=fake.port)
        self.assertEqual(len(bulbs), 1)
        self.assertEqual(bulbs[0].host, "127.0.0.1")
        self.assertEqual(bulbs[0].mac, "08:65:f0:37:e5:2f")
        self.assertEqual(bulbs[0].state.rgb, (255, 80, 0))
        self.assertEqual(fake.queries, 1)

    def test_discover_ignores_closed_port(self):
        bulbs = briturn.discover_bulbs(
            "127.0.0.1/32", scan_timeout=0.3, port=closed_port()
        )
        self.assertEqual(bulbs, [])

    def test_discover_ignores_malformed_reply(self):
        fake = FakeBulb(bad_queries=2)
        fake.start()
        self.addCleanup(fake.stop)
        bulbs = briturn.discover_bulbs("127.0.0.1/32", scan_timeout=1.0, port=fake.port)
        self.assertEqual(bulbs, [])
        # probe_bulb makes a single attempt; it does not retry during a sweep.
        self.assertEqual(fake.queries, 1)

    def test_probe_bulb_returns_none_for_no_listener(self):
        self.assertIsNone(
            briturn.probe_bulb("127.0.0.1", timeout=0.3, port=closed_port())
        )

    def test_lookup_mac_parses_neighbour_table(self):
        output = "192.168.1.39 dev wlp3s0 lladdr 08:65:F0:37:E3:BD REACHABLE\n"
        with mock.patch.object(briturn, "_run_ip", return_value=output) as run:
            self.assertEqual(briturn.lookup_mac("192.168.1.39"), "08:65:f0:37:e3:bd")
        run.assert_called_once_with("-4", "neigh", "show", "192.168.1.39")
        with mock.patch.object(briturn, "_run_ip", return_value="192.168.1.40 dev wlp3s0 FAILED\n"):
            self.assertIsNone(briturn.lookup_mac("192.168.1.40"))
        with mock.patch.object(briturn, "_run_ip", side_effect=briturn.BriturnError("no ip")):
            self.assertIsNone(briturn.lookup_mac("192.168.1.40"))

    def test_default_scan_networks_uses_default_route(self):
        route = "default via 192.168.1.1 dev wlp3s0 proto dhcp src 192.168.1.41 metric 600\n"
        addr = "4: wlp3s0    inet 192.168.1.41/24 brd 192.168.1.255 scope global dynamic wlp3s0\n"

        def fake_ip(*args: str) -> str:
            if args[:2] == ("-4", "route"):
                return route
            return addr

        with mock.patch.object(briturn, "_run_ip", side_effect=fake_ip):
            networks = briturn.default_scan_networks()
        self.assertEqual([str(n) for n in networks], ["192.168.1.0/24"])

    def test_default_scan_networks_caps_large_networks_to_24(self):
        route = "default via 10.1.0.1 dev eth0 proto dhcp src 10.1.2.3 metric 100\n"

        def fake_ip(*args: str) -> str:
            if args[:2] == ("-4", "route"):
                return route
            return "2: eth0    inet 10.1.2.3/16 brd 10.1.255.255 scope global eth0\n"

        with mock.patch.object(briturn, "_run_ip", side_effect=fake_ip):
            networks = briturn.default_scan_networks()
        self.assertEqual([str(n) for n in networks], ["10.1.2.0/24"])

    def test_default_scan_networks_fallback_skips_cgnat(self):
        def fake_ip(*args: str) -> str:
            if args[:2] == ("-4", "route"):
                return ""
            return (
                "2: eth0    inet 192.168.1.41/24 brd 192.168.1.255 scope global eth0\n"
                "3: tailscale0    inet 100.79.130.122/32 scope global tailscale0\n"
                "4: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0\n"
            )

        with mock.patch.object(briturn, "_run_ip", side_effect=fake_ip):
            networks = briturn.default_scan_networks()
        self.assertEqual(
            [str(n) for n in networks], ["192.168.1.0/24", "172.17.0.0/24"]
        )

    def test_default_scan_networks_errors_when_no_lan(self):
        with mock.patch.object(briturn, "_run_ip", return_value=""):
            with self.assertRaises(briturn.BriturnError) as ctx:
                briturn.default_scan_networks()
        self.assertIn("--subnet", str(ctx.exception))

    def test_unreachable_host_retries_once_and_raises(self):
        started = time.monotonic()
        with self.assertRaises(briturn.BriturnError) as ctx:
            briturn.set_power("127.0.0.1", True, timeout=0.3, port=closed_port())
        elapsed = time.monotonic() - started
        self.assertIn("could not talk to 127.0.0.1", str(ctx.exception))
        self.assertGreaterEqual(elapsed, 0.12)


if __name__ == "__main__":
    unittest.main()
