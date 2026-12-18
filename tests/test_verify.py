"""Independent verifier regression tests for task-3 (offline; no bulbs needed).

These tests complement the author's suite.  They pin the protocol vectors,
state-parser bounds/flags, host expansion, brightness edge cases (off / black /
effect / zero-white), and the CLI's JSON error shapes and exit codes that were
found broken during verification and then fixed by the lead.

Run:
    python3 -m unittest tests.test_verify -v
    python3 -m unittest discover -s tests -p 'test_*.py'
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import briturn  # noqa: E402

CLI = [sys.executable, str(ROOT / "briturn.py")]
LIVE_WHITE_RAW = bytes.fromhex("81 35 23 61 30 4f 00 00 00 08 0a f7 0f d1")
LIVE_WHITE_COOL_RAW = bytes.fromhex("81 35 23 61 30 50 00 00 00 08 0a f7 0f d2")
README_WHITE_RAW = bytes.fromhex("81 35 23 61 30 64 00 00 00 06 0a f9 0f e6")


def state_frame(
    *,
    power: int = 0x23,
    rgb: tuple[int, int, int] = (0, 0, 0),
    ww: int = 0,
    cw: int = 0,
    mode_flag: int = 0xF0,
    mode_bytes: tuple[int, int, int] = (0x61, 0x30, 0x4F),
    model: int = 0x35,
) -> bytes:
    """Build a 14-byte state reply with an independently computed checksum."""
    body = bytes(
        [0x81, model, power, *mode_bytes, *rgb, ww, 0x0A, cw, mode_flag]
    )
    return body + bytes([sum(body) & 0xFF])


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        CLI + list(args), capture_output=True, text=True, timeout=30
    )


class ProtocolVectorTests(unittest.TestCase):
    def test_power_query_and_colour_frames(self):
        self.assertEqual(briturn.power_frame(True), bytes.fromhex("7123f084"))
        self.assertEqual(briturn.power_frame(False), bytes.fromhex("7124f085"))
        self.assertEqual(briturn.query_frame(), bytes.fromhex("818a8b96"))
        self.assertEqual(
            briturn.rgb_frame(255, 80, 0), bytes.fromhex("31ff50000000f00f7f")
        )
        self.assertEqual(
            briturn.cct_frame(3, 252), bytes.fromhex("3100000003fc0f0f4e")
        )
        self.assertEqual(
            briturn.effect_frame(0x25, 80), bytes.fromhex("6125070f9c")
        )
        self.assertEqual(
            briturn.effect_frame(0x38, 100), bytes.fromhex("6138010fa9")
        )

    def test_effect_speed_zero_is_slowest_and_100_fastest(self):
        # README: --speed 0-100; 0 = slowest delay 31, 100 = fastest delay 1.
        self.assertEqual(briturn._speed_percent("0"), 0)
        self.assertEqual(briturn._speed_percent("100"), 100)
        self.assertEqual(briturn.speed_to_delay(0), 31)
        self.assertEqual(briturn.speed_to_delay(100), 1)
        self.assertEqual(briturn.speed_to_delay(80), 7)
        self.assertEqual(briturn.speed_to_delay(50), 16)
        self.assertEqual(briturn.speed_to_delay(-10), 31)
        self.assertEqual(briturn.speed_to_delay(200), 1)
        self.assertEqual(
            briturn.effect_frame(0x25, 0), bytes.fromhex("61251f0fb4")
        )
        self.assertEqual(
            briturn.effect_frame(0x25, 100), bytes.fromhex("6125010f96")
        )

    def test_unknown_effect_id_is_rejected(self):
        with self.assertRaises(ValueError):
            briturn.effect_frame(0x20)
        self.assertIsNone(briturn.effect_name(0x7F))

    def test_checksums_match_independent_sum_of_prior_bytes(self):
        frames = [
            "7123f084",
            "7124f085",
            "818a8b96",
            "31ff50000000f00f7f",
            "3100000003fc0f0f4e",
            "6125070f9c",
            "6138010fa9",
        ]
        for hex_frame in frames:
            frame = bytes.fromhex(hex_frame)
            with self.subTest(frame=hex_frame):
                self.assertEqual(frame[-1], sum(frame[:-1]) & 0xFF)

    def test_state_reply_checksums_match_independent_sum(self):
        for raw in (LIVE_WHITE_RAW, LIVE_WHITE_COOL_RAW, README_WHITE_RAW):
            with self.subTest(raw=raw.hex()):
                self.assertEqual(len(raw), 14)
                self.assertEqual(raw[-1], sum(raw[:-1]) & 0xFF)


class StateParsingTests(unittest.TestCase):
    def test_white_state_from_live_readback(self):
        state = briturn.parse_state(LIVE_WHITE_RAW)
        assert state is not None
        self.assertEqual(state.model, 0x35)
        self.assertTrue(state.is_on)
        self.assertEqual(state.mode, "white")
        self.assertEqual(state.rgb, (0, 0, 0))
        self.assertEqual((state.ww, state.cw), (8, 247))
        self.assertEqual(state.kelvin, 6381)
        self.assertEqual(state.brightness, 255)
        self.assertEqual(state.brightness_percent, 100)
        self.assertIsNone(state.effect)
        self.assertEqual(state.mode_bytes, bytes.fromhex("61304f"))
        self.assertEqual(state.raw, LIVE_WHITE_RAW)

    def test_readme_example_white_state(self):
        state = briturn.parse_state(README_WHITE_RAW)
        assert state is not None
        self.assertEqual((state.ww, state.cw), (6, 249))
        self.assertEqual(state.kelvin, 6411)
        self.assertIsNone(state.effect)

    def test_rgb_state_and_effect_state(self):
        rgb_raw = state_frame(rgb=(255, 128, 0), mode_flag=0xF0)
        rgb_state = briturn.parse_state(rgb_raw)
        assert rgb_state is not None
        self.assertEqual(rgb_state.mode, "rgb")
        self.assertEqual(rgb_state.rgb, (255, 128, 0))
        self.assertEqual(rgb_state.brightness, 255)
        self.assertEqual(rgb_state.brightness_percent, 100)
        self.assertIsNone(rgb_state.kelvin)
        self.assertIsNone(rgb_state.effect)

        effect_raw = state_frame(
            rgb=(182, 255, 0), mode_flag=0xF0, mode_bytes=(0x25, 0x30, 0x4F)
        )
        effect_state = briturn.parse_state(effect_raw)
        assert effect_state is not None
        self.assertEqual(effect_state.effect, 0x25)
        self.assertEqual(briturn.effect_name(effect_state.effect), "colorloop")
        self.assertEqual(effect_state.mode, "rgb")
        self.assertEqual(effect_state.mode_bytes, bytes.fromhex("25304f"))

    def test_off_state_parses(self):
        state = briturn.parse_state(state_frame(power=0x24, ww=8, cw=247, mode_flag=0x0F))
        assert state is not None
        self.assertFalse(state.is_on)
        self.assertEqual(state.mode, "white")
        self.assertEqual(state.brightness, 255)
        self.assertIsNone(state.effect)

    def test_zero_rgb_and_zero_white_states(self):
        black = briturn.parse_state(state_frame(rgb=(0, 0, 0), mode_flag=0xF0))
        assert black is not None
        self.assertEqual(black.mode, "rgb")
        self.assertEqual(black.brightness, 0)
        self.assertEqual(black.brightness_percent, 0)
        self.assertIsNone(black.kelvin)

        zero_white = briturn.parse_state(state_frame(ww=0, cw=0, mode_flag=0x0F))
        assert zero_white is not None
        self.assertEqual(zero_white.mode, "white")
        self.assertEqual(zero_white.brightness, 0)
        self.assertIsNone(zero_white.kelvin)
        self.assertEqual(briturn.ww_cw_to_kelvin(0, 0), 4000)

    def test_other_model_is_reported(self):
        state = briturn.parse_state(state_frame(ww=8, cw=247, mode_flag=0x0F, model=0x36))
        assert state is not None
        self.assertEqual(state.model, 0x36)

    def test_parse_state_rejects_bad_length_header_checksum_and_fields(self):
        valid = LIVE_WHITE_RAW
        self.assertIsNone(briturn.parse_state(valid[:13]))
        self.assertIsNone(briturn.parse_state(b""))

        wrong_header = bytearray(valid)
        wrong_header[0] = 0x82
        wrong_header[13] = sum(wrong_header[:13]) & 0xFF
        self.assertIsNone(briturn.parse_state(bytes(wrong_header)))

        bad_checksum = bytearray(valid)
        bad_checksum[13] ^= 0x01
        self.assertIsNone(briturn.parse_state(bytes(bad_checksum)))

        bad_power = bytearray(valid)
        bad_power[2] = 0x25
        bad_power[13] = sum(bad_power[:13]) & 0xFF
        self.assertIsNone(briturn.parse_state(bytes(bad_power)))

        bad_flag = bytearray(valid)
        bad_flag[12] = 0x55
        bad_flag[13] = sum(bad_flag[:13]) & 0xFF
        self.assertIsNone(briturn.parse_state(bytes(bad_flag)))

    def test_trailing_bytes_are_truncated(self):
        state = briturn.parse_state(LIVE_WHITE_RAW + b"\x00\x01\x02")
        assert state is not None
        self.assertEqual(state.raw, LIVE_WHITE_RAW)
        self.assertEqual(len(state.raw), 14)


class ConversionTests(unittest.TestCase):
    def test_kelvin_to_ww_cw_vectors_from_live_and_readme(self):
        self.assertEqual(briturn.kelvin_to_ww_cw(6455, 255), (3, 252))
        self.assertEqual(briturn.kelvin_to_ww_cw(6500, 255), (0, 255))
        self.assertEqual(briturn.kelvin_to_ww_cw(2700, 255), (255, 0))
        self.assertEqual(briturn.kelvin_to_ww_cw(4000, 255), (168, 87))
        self.assertEqual(briturn.kelvin_to_ww_cw(3000, 102), (94, 8))
        self.assertEqual(briturn.kelvin_to_ww_cw(4000, 102), (67, 35))
        self.assertEqual(briturn.kelvin_to_ww_cw(2000, 255), (255, 0))
        self.assertEqual(briturn.kelvin_to_ww_cw(8000, 255), (0, 255))
        self.assertEqual(briturn.kelvin_to_ww_cw(4000, 0), (0, 0))

    def test_ww_cw_to_kelvin_vectors(self):
        self.assertEqual(briturn.ww_cw_to_kelvin(6, 249), 6411)
        self.assertEqual(briturn.ww_cw_to_kelvin(8, 247), 6381)
        self.assertEqual(briturn.ww_cw_to_kelvin(95, 6), 2926)
        self.assertEqual(briturn.ww_cw_to_kelvin(255, 0), 2700)
        self.assertEqual(briturn.ww_cw_to_kelvin(0, 255), 6500)
        self.assertEqual(briturn.ww_cw_to_kelvin(0, 0), 4000)

    def test_rgb_scaling_and_unscaling(self):
        self.assertEqual(briturn.scale_rgb((255, 80, 0), 128), (128, 40, 0))
        self.assertEqual(briturn.unscale_rgb((153, 0, 0), 153), (255, 0, 0))
        self.assertEqual(briturn.unscale_rgb((38, 128, 0), 128), (76, 255, 0))
        self.assertEqual(briturn.unscale_rgb((0, 0, 0), 0), (0, 0, 0))
        self.assertEqual(briturn.unscale_rgb((76, 255, 0), 255), (76, 255, 0))
        self.assertEqual(briturn.scale_rgb((255, 80, 0), 0), (0, 0, 0))
        self.assertEqual(briturn.scale_rgb((255, 80, 0), 510), (255, 80, 0))

    def test_parse_color(self):
        self.assertEqual(briturn.parse_color("#ff8800"), (255, 136, 0))
        self.assertEqual(briturn.parse_color("ff8800"), (255, 136, 0))
        self.assertEqual(briturn.parse_color("#f80"), (255, 136, 0))
        self.assertEqual(briturn.parse_color("12,34,56"), (12, 34, 56))
        self.assertEqual(briturn.parse_color("red"), (255, 0, 0))
        for bad in ("", "notacolour", "#gg8800", "1,2", "1,2,3,4", "1,2,300"):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    briturn.parse_color(bad)

    def test_percent_and_speed_parsers(self):
        self.assertEqual(briturn._percent("1"), 1)
        self.assertEqual(briturn._percent("100"), 100)
        for bad in ("0", "101", "-1", "abc"):
            with self.subTest(value=bad):
                with self.assertRaises(argparse.ArgumentTypeError):
                    briturn._percent(bad)
        self.assertEqual(briturn._speed_percent("0"), 0)
        self.assertEqual(briturn._speed_percent("100"), 100)
        for bad in ("101", "-1", "abc"):
            with self.subTest(value=bad):
                with self.assertRaises(argparse.ArgumentTypeError):
                    briturn._speed_percent(bad)

    def test_argument_parser_accepts_speed_zero_and_rejects_bad_values(self):
        parser = briturn.build_parser()
        args = parser.parse_args(["effect", "colorloop", "--speed", "0", "--host", "39"])
        self.assertEqual(args.speed, 0)
        args = parser.parse_args(["effect", "colorloop", "--host", "39"])
        self.assertEqual(args.speed, 80)
        for argv in (
            ["effect", "colorloop", "--speed", "101", "--host", "39"],
            ["effect", "colorloop", "--speed", "-1", "--host", "39"],
            ["brightness", "0", "--host", "39"],
            ["brightness", "101", "--host", "39"],
            ["color", "notacolour", "--host", "39"],
            ["on", "--timeout", "0", "--host", "39"],
            ["white", "--kelvin", "2000", "--host", "39"],
        ):
            with self.subTest(argv=argv):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        parser.parse_args(argv)
                self.assertEqual(caught.exception.code, 2)


class HostExpansionTests(unittest.TestCase):
    def test_comma_semicolon_space_and_dedupe(self):
        hosts = briturn.expand_hosts(
            ["39,40", "39; 40 .41", "192.168.1.42", "192.168.1.39", "39"],
            "192.168.1.0/24",
        )
        self.assertEqual(
            hosts,
            ["192.168.1.39", "192.168.1.40", "192.168.1.41", "192.168.1.42"],
        )

    def test_full_ip_and_all_tokens(self):
        self.assertEqual(briturn.expand_hosts(["192.168.1.39"]) or [], ["192.168.1.39"])
        self.assertIsNone(briturn.expand_hosts(["all"], "192.168.1.0/24"))
        self.assertIsNone(briturn.expand_hosts(["*"], "192.168.1.0/24"))
        self.assertIsNone(briturn.expand_hosts([]))
        self.assertIsNone(briturn.expand_hosts(None))
        self.assertIsNone(briturn.expand_hosts(["  "]))

    def test_invalid_shorthands_and_addresses(self):
        for bad in ("0", "255", "300", "192.168.1", "192.168.1.256", "::1", "abc"):
            with self.subTest(value=bad):
                with self.assertRaises(briturn.BriturnError):
                    briturn.expand_hosts([bad], "192.168.1.0/24")

    def test_short_host_uses_subnet_prefix(self):
        self.assertEqual(briturn.expand_hosts(["39"], "192.168.7.0/24"), ["192.168.7.39"])
        self.assertEqual(briturn.expand_hosts([".39"], "192.168.7.5/24"), ["192.168.7.39"])
        # Documented limitation: only the first three octets of the network
        # address are used, so a /23 shorthand resolves on the lower /24 side.
        self.assertEqual(briturn.expand_hosts(["39"], "192.168.0.0/23"), ["192.168.0.39"])
        self.assertEqual(briturn._base_prefix("192.168.1.0/24"), "192.168.1")
        self.assertEqual(briturn._base_prefix("10.0.0.0/16"), "10.0.0")
        self.assertEqual(briturn._base_prefix("192.168.6.7/24"), "192.168.6")

    def test_invalid_subnet_raises_before_network_use(self):
        for bad in ("bogus", "192.168.1.0/33", "10.0.0.0/33", "::/64"):
            with self.subTest(subnet=bad):
                with self.assertRaises(briturn.BriturnError):
                    briturn.expand_hosts(["39"], bad)


class BrightnessActionTests(unittest.TestCase):
    def _run(self, state, level=50):
        assert state is not None
        args = argparse.Namespace(command="brightness", level=level, timeout=1.0)
        action = briturn._make_action(args)
        with mock.patch.object(briturn, "query_state", return_value=state), \
             mock.patch.object(briturn, "set_rgb") as set_rgb, \
             mock.patch.object(briturn, "set_cct") as set_cct:
            message = action("192.168.1.39")
        return message, set_rgb, set_cct

    def test_off_rgb_turns_on_preserving_colour(self):
        state = briturn.parse_state(
            state_frame(power=0x24, rgb=(255, 128, 0), mode_flag=0xF0)
        )
        message, set_rgb, set_cct = self._run(state)
        set_rgb.assert_called_once_with("192.168.1.39", 128, 64, 0, timeout=1.0)
        set_cct.assert_not_called()
        self.assertIn("turned on at ", message["message"])
        self.assertIn("preserved RGB #ff8000", message["message"])

    def test_rgb_black_falls_back_to_white(self):
        state = briturn.parse_state(state_frame(rgb=(0, 0, 0), mode_flag=0xF0))
        message, set_rgb, set_cct = self._run(state)
        set_cct.assert_called_once_with("192.168.1.39", 84, 44, timeout=1.0)
        set_rgb.assert_not_called()
        self.assertIn("current RGB was black", message["message"])

    def test_white_preserves_kelvin(self):
        state = briturn.parse_state(state_frame(ww=95, cw=6, mode_flag=0x0F))
        message, set_rgb, set_cct = self._run(state, level=30)
        set_cct.assert_called_once_with("192.168.1.39", 71, 5, timeout=1.0)
        set_rgb.assert_not_called()
        self.assertIn("preserved white 2926K", message["message"])

    def test_zero_white_falls_back_to_default_white(self):
        state = briturn.parse_state(state_frame(ww=0, cw=0, mode_flag=0x0F))
        message, _, set_cct = self._run(state)
        set_cct.assert_called_once_with("192.168.1.39", 84, 44, timeout=1.0)
        self.assertIn("preserved white 4000K", message["message"])

    def test_effect_state_is_replaced_by_rgb_frame(self):
        state = briturn.parse_state(
            state_frame(
                rgb=(76, 255, 0), mode_flag=0xF0, mode_bytes=(0x25, 0x30, 0x4F)
            )
        )
        assert state.effect == 0x25
        message, set_rgb, set_cct = self._run(state)
        set_rgb.assert_called_once_with("192.168.1.39", 38, 128, 0, timeout=1.0)
        set_cct.assert_not_called()
        self.assertIn("preserved RGB #4cff00", message["message"])


class CliErrorHandlingTests(unittest.TestCase):
    def test_status_json_invalid_host_returns_json_error(self):
        proc = run_cli("status", "--json", "--host", "300")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, "")
        data = json.loads(proc.stdout)
        self.assertEqual(data["bulbs"], [])
        self.assertEqual(len(data["errors"]), 1)
        self.assertEqual(data["errors"][0]["host"], "300")
        self.assertIn("last octet", data["errors"][0]["error"])
        self.assertNotIn("error", data)

    def test_status_json_invalid_subnet_returns_json_error(self):
        proc = run_cli("status", "--json", "--host", "39", "--subnet", "bogus")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, "")
        data = json.loads(proc.stdout)
        self.assertEqual(data["bulbs"], [])
        self.assertEqual(data["errors"][0]["host"], "39")
        self.assertIn("invalid --subnet", data["errors"][0]["error"])

    def test_discover_json_bad_subnet_uses_errors_list(self):
        proc = run_cli("discover", "--json", "--subnet", "10.0.0.0/16")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, "")
        data = json.loads(proc.stdout)
        self.assertEqual(data["bulbs"], [])
        self.assertNotIn("error", data)
        self.assertEqual(data["errors"][0]["host"], "10.0.0.0/16")
        self.assertIn("too large", data["errors"][0]["error"])

    def test_status_bad_subnet_plain_error_on_stderr(self):
        proc = run_cli("status", "--subnet", "10.0.0.0/16")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("too large", proc.stderr)

    def test_write_json_target_error_shape(self):
        proc = run_cli("on", "--json", "--host", "300")
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertEqual(data["action"], "on")
        self.assertFalse(data["ok"])
        self.assertEqual(data["results"], [])
        self.assertIn("last octet", data["error"])

    def test_usage_errors_exit_2_without_network(self):
        cases = [
            ["bogus"],
            ["color", "notacolour", "--host", "39"],
            ["brightness", "0", "--host", "39"],
            ["effect", "colorloop", "--speed", "101", "--host", "39"],
            ["effect", "sparkle", "--host", "39"],
            ["on", "--timeout", "0", "--host", "39"],
            ["white", "--kelvin", "2000", "--host", "39"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                proc = run_cli(*argv)
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(proc.stdout, "")
                self.assertTrue(proc.stderr)
                self.assertNotIn("error: could not", proc.stderr)


if __name__ == "__main__":
    unittest.main()
