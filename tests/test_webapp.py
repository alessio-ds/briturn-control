#!/usr/bin/env python3
"""Tests for the local web app backend (webapp.py).

Nothing touches the LAN: the endpoint handlers are exercised through a real
in-process HTTP server, and ``api_status`` / ``api_action`` are patched so no
real bulb is queried or written to.
"""

from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import webapp
import briturn


def _make_bulb_dict(host, mode="white", kelvin=2700, effect=None):
    return {
        "host": host,
        "mac": "08:65:f0:00:00:01",
        "model": "0x35",
        "power": "on",
        "is_on": True,
        "mode": mode,
        "brightness": 102,
        "brightness_percent": 40,
        "kelvin": kelvin,
        "ww": 102,
        "cw": 0,
        "mode_bytes": "61 30 07",
        "raw": "81 35 23 61 30 07 00 00 00 66 0a 00 0f f0",
        "effect": effect,
    }


def _set_server():
    server = webapp.make_server("127.0.0.1", 0, subnet=None, timeout=1.0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _parse_body(body: str):
    body = body.strip()
    if not body:
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


class WebAppEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _set_server()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def request(self, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method
        )
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, _parse_body(exc.read().decode("utf-8"))
        return response.status, _parse_body(body)

    def test_serves_index_and_static(self):
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Briturn", body)
        status, body = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith("/*") or body.startswith("(function"))
        status, body = self.request("GET", "/static/favicon.svg")
        self.assertEqual(status, 200)
        self.assertIn("svg", body.lower())

    def test_meta_endpoint(self):
        status, meta = self.request("GET", "/api/meta")
        self.assertEqual(status, 200)
        self.assertIn("version", meta)
        self.assertGreaterEqual(len(meta["effects"]), 1)
        self.assertEqual(meta["kelvin"]["min"], briturn.MIN_KELVIN)
        self.assertEqual(meta["kelvin"]["max"], briturn.MAX_KELVIN)
        self.assertEqual(meta["brightness"]["min"], 1)
        self.assertEqual(meta["brightness"]["max"], 100)
        self.assertEqual(meta["speed"]["min"], 0)
        self.assertEqual(meta["speed"]["max"], 100)

    def test_status_returns_patched_bulbs(self):
        with mock.patch(
            "webapp.api_status",
            return_value={"bulbs": [_make_bulb_dict("192.168.1.39")], "errors": []},
        ):
            status, body = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["bulbs"]), 1)
        self.assertEqual(body["bulbs"][0]["host"], "192.168.1.39")
        self.assertEqual(body["errors"], [])

    def test_status_with_invalid_host(self):
        status, _ = self.request("GET", "/api/status?hosts=999.999.1.1")
        self.assertEqual(status, 400)

    def test_status_timeout_validation(self):
        status, _ = self.request("GET", "/api/status?timeout=0")
        self.assertEqual(status, 400)

    def test_status_bad_subnet(self):
        status, _ = self.request("GET", "/api/status?subnet=not-a-subnet")
        self.assertEqual(status, 400)

    def test_action_validation(self):
        bad = [
            ({"command": "bogus", "hosts": ["192.168.1.39"], "params": {}}),
            (
                {
                    "command": "effect",
                    "hosts": ["192.168.1.39"],
                    "params": {"name": "bogus"},
                }
            ),
            (
                {
                    "command": "color",
                    "hosts": ["192.168.1.39"],
                    "params": {"color": "not-a-color"},
                }
            ),
            (
                {
                    "command": "white",
                    "hosts": ["192.168.1.39"],
                    "params": {"kelvin": 9999},
                }
            ),
            (
                {
                    "command": "brightness",
                    "hosts": ["192.168.1.39"],
                    "params": {"level": 0},
                }
            ),
            (
                {"command": "color", "hosts": ["192.168.1.39"], "params": {}},
            ),
        ]
        for payload in bad:
            with self.subTest(payload=payload):
                status, body = self.request("POST", "/api/action", payload)
                self.assertEqual(status, 400, payload)
                self.assertFalse(body["ok"], payload)

    def test_action_success_returns_results(self):
        payload = {
            "command": "on",
            "hosts": ["192.168.1.39", "192.168.1.40"],
            "params": {},
        }
        with mock.patch(
            "webapp.api_action",
            return_value={
                "action": "on",
                "ok": True,
                "results": [
                    {"host": "192.168.1.39", "ok": True, "message": "power ON sent"},
                    {"host": "192.168.1.40", "ok": True, "message": "power ON sent"},
                ],
            },
        ):
            status, body = self.request("POST", "/api/action", payload)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(len(body["results"]), 2)

    def test_action_one_failure(self):
        payload = {
            "command": "on",
            "hosts": ["192.168.1.39"],
            "params": {},
        }
        with mock.patch(
            "webapp.api_action",
            return_value={
                "action": "on",
                "ok": False,
                "results": [
                    {
                        "host": "192.168.1.39",
                        "ok": False,
                        "error": "could not talk to 192.168.1.39:5577",
                    }
                ],
            },
        ):
            status, body = self.request("POST", "/api/action", payload)
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(body["results"][0]["ok"], False)

    def test_unknown_endpoints_404(self):
        status, body = self.request("GET", "/api/other")
        self.assertEqual(status, 404)
        self.assertEqual(body, {"error": "unknown API endpoint"})
        status, body = self.request("GET", "/nope")
        self.assertEqual(status, 404)
        self.assertEqual(body.strip(), "Not found")
        status, body = self.request("POST", "/api/action")
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])


if __name__ == "__main__":
    unittest.main()
