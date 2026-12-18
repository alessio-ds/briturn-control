"""Live tests against the real 192.168.1.39/.40 bulbs.

Skipped by default.  Run explicitly with:

    BRITURN_LIVE=1 python3 -m unittest tests.test_live -v

The test saves each bulb's original state, exercises RGB, CCT, off and on
(with the ~2 s settle time the firmware needs), then restores the original
power/mode/colour and checks the readback.  Model 0x35 firmware runs commands
through an LED calibration table: low channel values read back a few counts
lower (12,34,56 was measured as 11,32,53; 6,249 CCT as 8,247).  The RGB test
therefore uses a full-scale red channel, which round-trips exactly, and all
restore checks use a small tolerance.  The extreme-cool pair (3,252) itself
reads back as 6,249.
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import briturn  # noqa: E402

LIVE = os.environ.get("BRITURN_LIVE") == "1"
SETTLE = briturn.WAIT_SETTLE_SECONDS + 0.1


@unittest.skipUnless(LIVE, "set BRITURN_LIVE=1 to run tests against real bulbs")
class LiveBulbTests(unittest.TestCase):
    def test_real_bulbs_round_trip_and_restore(self):
        bulbs = briturn.discover_bulbs()
        self.assertTrue(
            bulbs,
            "no Briturn/Zengge bulbs answered on the LAN; are they powered and on Wi-Fi?",
        )
        for bulb in bulbs:
            with self.subTest(host=bulb.host):
                self._exercise(bulb.host)

    def _wait_until(self, host: str, predicate, timeout: float = 5.0):
        """Poll until the bulb reports the expected state or time runs out.

        A single read 2.1 s after a write is normally enough, but the firmware
        occasionally reports an intermediate fade state for a few seconds.  A
        live test should not fail on one such read.
        """
        deadline = time.monotonic() + timeout
        state = briturn.query_bulb(host).state
        while not predicate(state) and time.monotonic() < deadline:
            time.sleep(0.5)
            state = briturn.query_bulb(host).state
        return state

    def _send_and_wait(self, host: str, send, predicate, timeout: float = 5.0):
        """Send one command, poll for its result, and retry once if needed.

        The .40 bulb occasionally reported an intermediate fade/scale state
        (e.g. 192/63 for a 120/40 request) for longer than a single read window;
        a second identical frame after the poll recovers it.
        """
        send()
        time.sleep(SETTLE)
        state = self._wait_until(host, predicate, timeout)
        if not predicate(state):
            send()
            time.sleep(SETTLE)
            state = self._wait_until(host, predicate, timeout)
        return state

    @staticmethod
    def _restored_matches(state: briturn.BulbState, original: briturn.BulbState) -> bool:
        if state.is_on != original.is_on or state.mode != original.mode:
            return False
        if original.mode == "rgb":
            return all(abs(got - want) <= 4 for got, want in zip(state.rgb, original.rgb))
        return abs(state.ww - original.ww) <= 4 and abs(state.cw - original.cw) <= 4

    def _exercise(self, host: str) -> None:
        original = briturn.query_bulb(host)
        try:
            # RGB: the colour frame itself turns the bulb on.  Full-scale red
            # with small G/B avoids the low-value calibration table and reads
            # back exactly on this model.
            state = self._send_and_wait(
                host,
                lambda: briturn.set_rgb(host, 255, 80, 0),
                lambda s: s.is_on and s.mode == "rgb" and s.rgb == (255, 80, 0),
            )
            self.assertTrue(state.is_on)
            self.assertEqual(state.mode, "rgb")
            self.assertEqual(state.rgb, (255, 80, 0))

            # CCT: mid-warm white.
            state = self._send_and_wait(
                host,
                lambda: briturn.set_cct(host, 120, 40),
                lambda s: (
                    s.is_on
                    and s.mode == "white"
                    and abs(s.ww - 120) <= 2
                    and abs(s.cw - 40) <= 2
                    and abs((s.ww + s.cw) - 160) <= 3
                ),
            )
            self.assertTrue(state.is_on)
            self.assertEqual(state.mode, "white")
            self.assertLessEqual(abs(state.ww - 120), 2)
            self.assertLessEqual(abs(state.cw - 40), 2)
            self.assertLessEqual(abs((state.ww + state.cw) - 160), 3)

            # Power off/on.  A query immediately after the write can still show
            # the old power state; SETTLE is the empirically safe wait.
            state = self._send_and_wait(
                host, lambda: briturn.set_power(host, False), lambda s: not s.is_on
            )
            self.assertFalse(state.is_on)

            state = self._send_and_wait(
                host, lambda: briturn.set_power(host, True), lambda s: s.is_on
            )
            self.assertTrue(state.is_on)
        finally:
            self._restore(host, original)

    def _restore(self, host: str, original: briturn.Bulb) -> None:
        original = original.state

        def send_restore() -> None:
            if original.mode == "rgb":
                briturn.set_rgb(host, *original.rgb)
            else:
                briturn.set_cct(host, original.ww, original.cw)
            time.sleep(SETTLE)
            if not original.is_on:
                briturn.set_power(host, False)
                time.sleep(SETTLE)

        send_restore()
        restored = self._wait_until(
            host, lambda s: self._restored_matches(s, original), timeout=5.0
        )
        if not self._restored_matches(restored, original):
            # One retry: a white/CCT frame can occasionally be ignored while
            # the bulb is settling (same caveat as stopping effects).
            send_restore()
            restored = self._wait_until(
                host, lambda s: self._restored_matches(s, original), timeout=5.0
            )
        self.assertEqual(restored.is_on, original.is_on)
        self.assertEqual(restored.mode, original.mode)
        if original.mode == "rgb":
            for got, want in zip(restored.rgb, original.rgb):
                self.assertLessEqual(abs(got - want), 4, (restored.rgb, original.rgb))
        else:
            self.assertLessEqual(abs(restored.ww - original.ww), 4)
            self.assertLessEqual(abs(restored.cw - original.cw), 4)


if __name__ == "__main__":
    unittest.main()
