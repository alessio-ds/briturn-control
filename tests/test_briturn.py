"""Unit tests for the pure (network-free) parts of briturn.py.

Run with:
    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import briturn  # noqa: E402


WHITE_RAW_ORIGINAL = bytes.fromhex("813523613038000000030afc0fba")
WHITE_RAW_CURRENT = bytes.fromhex("813523613038000000060af90fba")
RGB_RAW = bytes.fromhex("813523613038ff5000000a00f0eb")
OFF_WHITE_RAW = bytes.fromhex("813524613038000000030afc0fbb")
EFFECT_RAW = bytes.fromhex("81352325304fb6ff00000a00f02c")


class FrameTests(unittest.TestCase):
    def test_known_protocol_vectors(self):
        self.assertEqual(briturn.query_frame(), bytes.fromhex("818a8b96"))
        self.assertEqual(briturn.power_frame(True), bytes.fromhex("7123f084"))
        self.assertEqual(briturn.power_frame(False), bytes.fromhex("7124f085"))
        self.assertEqual(briturn.rgb_frame(255, 0, 0), bytes.fromhex("31ff00000000f00f2f"))
        self.assertEqual(briturn.cct_frame(3, 252), bytes.fromhex("3100000003fc0f0f4e"))
        self.assertEqual(briturn.effect_frame(0x25, 80), bytes.fromhex("6125070f9c"))
        self.assertEqual(briturn.effect_frame(0x38, 100), bytes.fromhex("6138010fa9"))

    def test_frame_lengths_and_checksums(self):
        frames = [
            briturn.query_frame(),
            briturn.power_frame(True),
            briturn.power_frame(False),
            briturn.rgb_frame(1, 2, 3),
            briturn.cct_frame(10, 20),
        ]
        for frame in frames:
            self.assertEqual(frame[-1], briturn.checksum(frame[:-1]))
            self.assertEqual(frame[-1], sum(frame[:-1]) & 0xFF)

    def test_rgb_and_cct_are_clamped(self):
        self.assertEqual(briturn.rgb_frame(300, -5, 10), briturn.rgb_frame(255, 0, 10))
        self.assertEqual(briturn.cct_frame(300, -5), briturn.cct_frame(255, 0))
        self.assertEqual(briturn.rgb_frame(0, 40, 255), bytes.fromhex("310028ff0000f00f57"))

    def test_make_frame_and_checksum(self):
        self.assertEqual(briturn.checksum(bytes([1, 2, 255])), 0x02)
        self.assertEqual(briturn.make_frame(0x81, 0x8A, 0x8B), briturn.query_frame())
        self.assertEqual(len(briturn.rgb_frame(1, 2, 3)), 9)
        self.assertEqual(len(briturn.cct_frame(1, 2)), 9)
        self.assertEqual(len(briturn.power_frame(False)), 4)
        self.assertEqual(len(briturn.effect_frame(0x25)), 5)

    def test_effect_speed_mapping(self):
        self.assertEqual(briturn.speed_to_delay(100), 1)
        self.assertEqual(briturn.speed_to_delay(80), 7)
        self.assertEqual(briturn.speed_to_delay(0), 31)
        self.assertEqual(briturn.speed_to_delay(-10), 31)
        self.assertEqual(briturn.speed_to_delay(500), 1)
        with self.assertRaises(ValueError):
            briturn.effect_frame(0x24)


class StateParsingTests(unittest.TestCase):
    def test_parse_white_on_state(self):
        state = briturn.parse_state(WHITE_RAW_ORIGINAL)
        self.assertIsNotNone(state)
        assert state is not None
        self.assertEqual(state.model, 0x35)
        self.assertTrue(state.is_on)
        self.assertEqual(state.mode, "white")
        self.assertEqual(state.rgb, (0, 0, 0))
        self.assertEqual((state.ww, state.cw), (3, 252))
        self.assertEqual(state.mode_bytes, bytes([0x61, 0x30, 0x38]))
        self.assertEqual(state.brightness, 255)
        self.assertEqual(state.brightness_percent, 100)
        self.assertEqual(state.kelvin, 6455)
        self.assertEqual(state.raw, WHITE_RAW_ORIGINAL)

    def test_parse_current_cool_white(self):
        state = briturn.parse_state(WHITE_RAW_CURRENT)
        assert state is not None
        self.assertEqual((state.ww, state.cw), (6, 249))
        self.assertEqual(state.kelvin, 6411)

    def test_parse_rgb_state(self):
        state = briturn.parse_state(RGB_RAW)
        assert state is not None
        self.assertTrue(state.is_on)
        self.assertEqual(state.mode, "rgb")
        self.assertEqual(state.rgb, (255, 80, 0))
        self.assertIsNone(state.kelvin)
        self.assertEqual(state.brightness, 255)
        self.assertEqual(state.brightness_percent, 100)

    def test_parse_off_state_keeps_remembered_colour(self):
        state = briturn.parse_state(OFF_WHITE_RAW)
        assert state is not None
        self.assertFalse(state.is_on)
        self.assertEqual(state.mode, "white")
        self.assertEqual((state.ww, state.cw), (3, 252))
        self.assertEqual(state.brightness, 255)

    def test_parse_effect_state(self):
        state = briturn.parse_state(EFFECT_RAW)
        assert state is not None
        self.assertEqual(state.mode, "rgb")
        self.assertEqual(state.effect, 0x25)
        self.assertEqual(state.rgb, (182, 255, 0))
        self.assertEqual(briturn.effect_name(0x25), "colorloop")
        static = briturn.parse_state(WHITE_RAW_CURRENT)
        assert static is not None
        self.assertIsNone(static.effect)

    def test_parse_accepts_trailing_bytes(self):
        state = briturn.parse_state(WHITE_RAW_ORIGINAL + b"\x00\x01")
        assert state is not None
        self.assertEqual(state.raw, WHITE_RAW_ORIGINAL)

    def test_parse_rejects_bad_inputs(self):
        self.assertIsNone(briturn.parse_state(b""))
        self.assertIsNone(briturn.parse_state(WHITE_RAW_ORIGINAL[:13]))
        self.assertIsNone(briturn.parse_state(b"\x01" + WHITE_RAW_ORIGINAL[1:]))

        bad_checksum = bytearray(WHITE_RAW_ORIGINAL)
        bad_checksum[-1] ^= 0x01
        self.assertIsNone(briturn.parse_state(bytes(bad_checksum)))

        bad_power = briturn.make_frame(0x81, 0x35, 0x22, 0x61, 0x30, 0x38, 0, 0, 0, 3, 0x0A, 0xFC, 0x0F)
        self.assertIsNone(briturn.parse_state(bad_power))

        bad_mode_flag = briturn.make_frame(0x81, 0x35, 0x23, 0x61, 0x30, 0x38, 0, 0, 0, 3, 0x0A, 0xFC, 0x55)
        self.assertIsNone(briturn.parse_state(bad_mode_flag))

    def test_white_brightness_and_kelvin_edge_cases(self):
        zero = briturn.parse_state(
            briturn.make_frame(0x81, 0x35, 0x23, 0x60, 0x30, 0x38, 0, 0, 0, 0, 0x0A, 0, 0x0F)
        )
        assert zero is not None
        self.assertEqual(zero.brightness, 0)
        self.assertEqual(zero.brightness_percent, 0)
        self.assertIsNone(zero.kelvin)

        over = briturn.parse_state(
            briturn.make_frame(0x81, 0x35, 0x23, 0x60, 0x30, 0x38, 0, 0, 0, 200, 0x0A, 200, 0x0F)
        )
        assert over is not None
        self.assertEqual(over.brightness, 255)
        self.assertEqual(over.brightness_percent, 100)
        self.assertEqual(over.kelvin, 4600)

    def test_rgb_brightness_uses_max_channel(self):
        state = briturn.parse_state(
            briturn.make_frame(0x81, 0x35, 0x23, 0x61, 0x30, 0x38, 0, 0, 63, 0, 0x0A, 0, 0xF0)
        )
        assert state is not None
        self.assertEqual(state.mode, "rgb")
        self.assertEqual(state.brightness, 63)
        self.assertEqual(state.brightness_percent, 25)
        self.assertEqual(state.rgb, (0, 0, 63))


class ColorConversionTests(unittest.TestCase):
    def test_kelvin_endpoints(self):
        self.assertEqual(briturn.kelvin_to_ww_cw(2700, 255), (255, 0))
        self.assertEqual(briturn.kelvin_to_ww_cw(6500, 255), (0, 255))
        self.assertEqual(briturn.ww_cw_to_kelvin(255, 0), 2700)
        self.assertEqual(briturn.ww_cw_to_kelvin(0, 255), 6500)

    def test_kelvin_midpoints(self):
        ww, cw = briturn.kelvin_to_ww_cw(4600, 255)
        self.assertEqual((ww, cw), (128, 127))
        self.assertEqual(ww + cw, 255)
        ww, cw = briturn.kelvin_to_ww_cw(4000, 255)
        self.assertEqual((ww, cw), (168, 87))
        self.assertEqual(briturn.ww_cw_to_kelvin(ww, cw), 3996)

    def test_kelvin_and_brightness_clamp(self):
        self.assertEqual(briturn.kelvin_to_ww_cw(1000, 255), (255, 0))
        self.assertEqual(briturn.kelvin_to_ww_cw(9000, 255), (0, 255))
        self.assertEqual(briturn.kelvin_to_ww_cw(4000, -10), (0, 0))
        self.assertEqual(briturn.kelvin_to_ww_cw(2700, 999), (255, 0))
        self.assertEqual(briturn.ww_cw_to_kelvin(-10, 0), briturn.DEFAULT_WHITE_KELVIN)
        self.assertEqual(briturn.ww_cw_to_kelvin(300, 0), 2700)
        self.assertEqual(briturn.ww_cw_to_kelvin(0, 0), briturn.DEFAULT_WHITE_KELVIN)
        self.assertEqual(briturn.ww_cw_to_kelvin(0, 999), 6500)

    def test_ww_cw_split_properties(self):
        previous_cw = -1
        for kelvin in range(2700, 6501, 100):
            ww, cw = briturn.kelvin_to_ww_cw(kelvin, 200)
            self.assertEqual(ww + cw, 200)
            self.assertGreaterEqual(ww, 0)
            self.assertGreaterEqual(cw, 0)
            self.assertLessEqual(ww, 200)
            self.assertLessEqual(cw, 200)
            self.assertGreaterEqual(cw, previous_cw)
            previous_cw = cw

    def test_kelvin_round_trip_is_close(self):
        for brightness in (50, 128, 255):
            tolerance = max(20, int(3800 / brightness) + 2)
            for kelvin in range(2700, 6501, 100):
                ww, cw = briturn.kelvin_to_ww_cw(kelvin, brightness)
                recovered = briturn.ww_cw_to_kelvin(ww, cw)
                self.assertLessEqual(
                    abs(recovered - kelvin),
                    tolerance,
                    f"kelvin={kelvin} brightness={brightness} ww={ww} cw={cw} "
                    f"recovered={recovered}",
                )

    def test_scale_and_unscale_rgb(self):
        self.assertEqual(briturn.scale_rgb((255, 128, 0), 128), (128, 64, 0))
        self.assertEqual(briturn.scale_rgb((20, 40, 60), 128), (10, 20, 30))
        self.assertEqual(briturn.scale_rgb((255, 255, 255), 51), (51, 51, 51))
        self.assertEqual(briturn.scale_rgb((255, 0, 0), 0), (0, 0, 0))
        self.assertEqual(briturn.scale_rgb((255, 0, 0), 999), (255, 0, 0))
        self.assertEqual(briturn.scale_rgb((255, 0, 0), -5), (0, 0, 0))
        self.assertEqual(briturn.unscale_rgb((128, 64, 0), 128), (255, 128, 0))
        self.assertEqual(briturn.unscale_rgb((0, 0, 63), 63), (0, 0, 255))
        self.assertEqual(briturn.unscale_rgb((10, 10, 10), 0), (0, 0, 0))
        self.assertEqual(briturn.unscale_rgb((10, 10, 10), 255), (10, 10, 10))
        self.assertEqual(briturn.unscale_rgb((255, 255, 255), 1), (255, 255, 255))

    def test_rgb_round_trip_for_bright_colours(self):
        for brightness in (64, 128, 200, 255):
            scaled = briturn.scale_rgb((255, 128, 0), brightness)
            recovered = briturn.unscale_rgb(scaled, brightness)
            self.assertLessEqual(abs(recovered[0] - 255), 1)
            self.assertLessEqual(abs(recovered[1] - 128), 2)
            self.assertEqual(recovered[2], 0)


class ColorParsingTests(unittest.TestCase):
    def test_valid_formats(self):
        cases = {
            "#ff8800": (255, 136, 0),
            "ff8800": (255, 136, 0),
            "#FF8800": (255, 136, 0),
            "#f80": (255, 136, 0),
            "f80": (255, 136, 0),
            "#000": (0, 0, 0),
            "12,34,56": (12, 34, 56),
            " 12, 34, 56 ": (12, 34, 56),
            "1,2,3": (1, 2, 3),
            "255,0,255": (255, 0, 255),
            "red": (255, 0, 0),
            " BLUE ": (0, 0, 255),
            "orange": (255, 128, 0),
            "purple": (128, 0, 255),
            "white": (255, 255, 255),
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(briturn.parse_color(value), expected)

    def test_invalid_formats(self):
        for value in (
            "",
            "   ",
            "nope",
            "#12345",
            "#1234567",
            "300,0,0",
            "-1,0,0",
            "1,2",
            "1,2,3,4",
            "1, 2, x",
            "#gggggg",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    briturn.parse_color(value)

    def test_format_color(self):
        self.assertEqual(briturn.format_color((255, 136, 0)), "#ff8800")
        self.assertEqual(briturn.format_color((0, 0, 0)), "#000000")
        self.assertEqual(briturn.format_color((0, 40, 255)), "#0028ff")


class HostExpansionTests(unittest.TestCase):
    def test_discovery_markers(self):
        for values in (None, [], [""], ["all"], ["*"], ["39", "all"]):
            with self.subTest(values=values):
                self.assertIsNone(briturn.expand_hosts(values, "192.168.1.0/24"))

    def test_short_octets_use_subnet_prefix(self):
        hosts = briturn.expand_hosts(
            ["39", ".40", "39", "192.168.1.41", "10.0.0.5"],
            subnet="192.168.1.0/24",
        )
        self.assertEqual(
            hosts,
            ["192.168.1.39", "192.168.1.40", "192.168.1.41", "10.0.0.5"],
        )

    def test_hosts_can_be_comma_or_space_separated(self):
        self.assertEqual(
            briturn.expand_hosts(["39, 40"], subnet="192.168.1.0/24"),
            ["192.168.1.39", "192.168.1.40"],
        )
        self.assertEqual(
            briturn.expand_hosts(["39 40"], subnet="192.168.1.0/24"),
            ["192.168.1.39", "192.168.1.40"],
        )

    def test_full_ip_needs_no_subnet(self):
        self.assertEqual(briturn.expand_hosts(["10.1.2.3"]), ["10.1.2.3"])

    def test_invalid_hosts_raise(self):
        for values in (["0"], ["255"], ["256"], ["-1"], ["abc"], ["1.2.3.999"]):
            with self.subTest(values=values):
                with self.assertRaises(briturn.BriturnError):
                    briturn.expand_hosts(values, subnet="192.168.1.0/24")

    def test_invalid_subnet_raises_for_short_host(self):
        with self.assertRaises(briturn.BriturnError):
            briturn.expand_hosts(["39"], subnet="not-a-cidr")
        with self.assertRaises(briturn.BriturnError):
            briturn.expand_hosts(["39"], subnet="::/64")

    def test_short_host_without_base_raises(self):
        with mock.patch.object(briturn, "_base_prefix", return_value=None):
            with self.assertRaises(briturn.BriturnError):
                briturn.expand_hosts(["39"])

    def test_scan_network_validation(self):
        networks = briturn._scan_networks("192.168.1.0/24")
        self.assertEqual(str(networks[0]), "192.168.1.0/24")
        with self.assertRaises(briturn.BriturnError):
            briturn._scan_networks("not-a-cidr")
        with self.assertRaises(briturn.BriturnError):
            briturn._scan_networks("::/64")
        with self.assertRaises(briturn.BriturnError):
            briturn._scan_networks("10.0.0.0/16")


class OutputFormattingTests(unittest.TestCase):
    def test_format_and_dict_for_white_bulb(self):
        state = briturn.parse_state(WHITE_RAW_ORIGINAL)
        assert state is not None
        bulb = briturn.Bulb(host="192.168.1.39", state=state, mac="08:65:f0:37:e3:bd")
        text = briturn.format_bulb(bulb)
        self.assertIn("192.168.1.39", text)
        self.assertIn("mac=08:65:f0:37:e3:bd", text)
        self.assertIn("power=ON", text)
        self.assertIn("mode=white", text)
        self.assertIn("cct=6455K", text)
        self.assertIn("brightness=255/255 (100%)", text)
        self.assertIn("ww=3", text)
        self.assertIn("cw=252", text)
        data = briturn.bulb_to_dict(bulb)
        self.assertEqual(data["power"], "on")
        self.assertTrue(data["is_on"])
        self.assertEqual(data["mode"], "white")
        self.assertEqual(data["kelvin"], 6455)
        self.assertEqual((data["ww"], data["cw"]), (3, 252))
        self.assertEqual(data["raw"], WHITE_RAW_ORIGINAL.hex(" "))
        json.dumps(data)  # must be JSON serialisable

    def test_format_and_dict_for_rgb_and_off_bulbs(self):
        state = briturn.parse_state(RGB_RAW)
        assert state is not None
        bulb = briturn.Bulb(host="192.168.1.40", state=state)
        text = briturn.format_bulb(bulb)
        self.assertIn("mode=rgb", text)
        self.assertIn("rgb=(255,80,0)", text)
        self.assertIn("brightness=255/255 (100%)", text)
        data = briturn.bulb_to_dict(bulb)
        self.assertEqual(data["rgb"], [255, 80, 0])
        self.assertEqual(data["color"], "#ff5000")
        self.assertNotIn("kelvin", data)

        off_state = briturn.parse_state(OFF_WHITE_RAW)
        assert off_state is not None
        off_bulb = briturn.Bulb(host="192.168.1.39", state=off_state)
        self.assertIn("power=OFF", briturn.format_bulb(off_bulb))
        self.assertFalse(briturn.bulb_to_dict(off_bulb)["is_on"])

    def test_format_and_dict_for_effect(self):
        state = briturn.parse_state(EFFECT_RAW)
        assert state is not None
        bulb = briturn.Bulb(host="192.168.1.39", state=state)
        text = briturn.format_bulb(bulb)
        self.assertIn("effect=colorloop(0x25)", text)
        self.assertIn("mode=rgb", text)
        data = briturn.bulb_to_dict(bulb)
        self.assertEqual(data["effect"], {"id": 0x25, "name": "colorloop"})
        json.dumps(data)


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.parser = briturn.build_parser()

    def test_color_parsing(self):
        args = self.parser.parse_args(
            ["color", "#ff8800", "--brightness", "60", "--host", "39", "--wait"]
        )
        self.assertEqual(args.command, "color")
        self.assertEqual(args.color, (255, 136, 0))
        self.assertEqual(args.brightness, 60)
        self.assertEqual(args.host, ["39"])
        self.assertEqual(args.wait, 2.0)
        self.assertFalse(args.json)

    def test_white_and_brightness_parsing(self):
        args = self.parser.parse_args(
            ["white", "--kelvin", "3000", "--brightness", "40", "--host", "192.168.1.39"]
        )
        self.assertEqual(args.command, "white")
        self.assertEqual(args.kelvin, 3000)
        self.assertEqual(args.brightness, 40)
        self.assertEqual(args.host, ["192.168.1.39"])

        args = self.parser.parse_args(["brightness", "50", "--host", "40"])
        self.assertEqual(args.command, "brightness")
        self.assertEqual(args.level, 50)

    def test_effect_parsing(self):
        args = self.parser.parse_args(
            ["effect", "colorloop", "--speed", "50", "--host", "39", "--wait"]
        )
        self.assertEqual(args.command, "effect")
        self.assertEqual(args.name, "colorloop")
        self.assertEqual(args.speed, 50)
        self.assertEqual(args.host, ["39"])
        self.assertEqual(args.wait, 2.0)
        default = self.parser.parse_args(["effect", "red_fade"])
        self.assertEqual(default.speed, 80)
        slowest = self.parser.parse_args(["effect", "red_fade", "--speed", "0"])
        self.assertEqual(slowest.speed, 0)

    def test_wait_forms(self):
        self.assertEqual(self.parser.parse_args(["on", "--wait"]).wait, 2.0)
        self.assertEqual(self.parser.parse_args(["on", "--wait", "0"]).wait, 0.0)
        self.assertEqual(self.parser.parse_args(["on", "--wait", "0.01"]).wait, 0.01)
        self.assertEqual(self.parser.parse_args(["on"]).wait, 0.0)

    def test_invalid_arguments_exit(self):
        bad_argv = [
            ["color", "not-a-colour"],
            ["color", "red", "--brightness", "0"],
            ["color", "red", "--brightness", "101"],
            ["white", "--kelvin", "2699"],
            ["white", "--kelvin", "6501"],
            ["brightness", "0"],
            ["brightness", "101"],
            ["effect", "not-an-effect"],
            ["effect", "colorloop", "--speed", "101"],
            ["on", "--timeout", "0"],
            ["on", "--timeout", "31"],
            ["on", "--wait", "-1"],
            ["on", "--wait", "31"],
        ]
        for argv in bad_argv:
            with self.subTest(argv=argv):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    with self.assertRaises(SystemExit):
                        self.parser.parse_args(argv)
                self.assertIn("error:", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
