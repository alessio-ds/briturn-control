#!/usr/bin/env python3
"""Local web interface for the Briturn / Zengge bulbs.

The app is intentionally dependency-free: a small ``http.server`` backend that
calls the functions in ``briturn.py`` and a static single-page frontend.  It
binds to all interfaces by default so you can use it from a phone on the same
LAN; use ``--bind 127.0.0.1`` to keep it local to this PC.

Typical use::

    ./webapp.py                        # http://<this-pc>:8080/
    ./webapp.py --bind 127.0.0.1       # local only
    ./webapp.py --port 9000 --subnet 192.168.1.0/24

There is no login.  The bulbs' own protocol is unauthenticated, so the web app
is meant for a trusted home LAN.  Do not expose it directly to the internet.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import parse_qs, urlparse

import briturn

try:  # Python 3.9+; keeps the module importable for type checkers that lack it
    from typing import Mapping
except ImportError:  # pragma: no cover
    Mapping = dict  # type: ignore[assignment]

WEB_DIR = Path(__file__).resolve().parent / "web"
DEFAULT_BIND = "0.0.0.0"
DEFAULT_PORT = 8080
DEFAULT_TIMEOUT = 3.0
MAX_BODY_BYTES = 64 * 1024
ALLOWED_COMMANDS = ("on", "off", "toggle", "color", "white", "brightness", "effect")
REQUEST_LOCK = threading.Lock()

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


class RequestError(ValueError):
    """A client-supplied request was malformed or out of range."""


# ---------------------------------------------------------------------------
# Parameter validation
# ---------------------------------------------------------------------------


def _normalize_hosts(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        raise RequestError("hosts must be a string or a list of strings")
    cleaned: list[str] = []
    for item in values:
        if not isinstance(item, str):
            raise RequestError("hosts must contain only strings")
        cleaned.append(item)
    return cleaned or None


def _normalize_subnet(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise RequestError("subnet must be a string")
    value = value.strip()
    return value or None


def _int_value(
    value: Any,
    name: str,
    low: int,
    high: int,
    *,
    default: int | None = None,
    required: bool = False,
) -> int:
    if value is None:
        if required:
            raise RequestError(f"{name} is required")
        if default is None:  # pragma: no cover - callers always pass a default
            raise RequestError(f"{name} is required")
        return default
    if isinstance(value, bool):
        raise RequestError(f"{name} must be an integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise RequestError(f"{name} must be an integer")
        number = int(value)
    elif isinstance(value, int):
        number = value
    elif isinstance(value, str):
        try:
            number = int(value.strip(), 10)
        except ValueError as exc:
            raise RequestError(f"{name} must be an integer") from exc
    else:
        raise RequestError(f"{name} must be an integer")
    if not low <= number <= high:
        raise RequestError(f"{name} must be between {low} and {high}")
    return number


def _timeout_value(value: Any, default: float = DEFAULT_TIMEOUT) -> float:
    if value is None:
        return default
    if isinstance(value, bool):
        raise RequestError("timeout must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise RequestError("timeout must be a number") from exc
    if not 0 < number <= 30:
        raise RequestError("timeout must be greater than 0 and at most 30 seconds")
    return number


def _scan_timeout(timeout: float) -> float:
    # Same fast sweep the CLI uses for discovery.
    return min(briturn.SCAN_TIMEOUT, max(0.25, timeout))


def _rgb_value(value: Any) -> tuple[int, int, int]:
    if isinstance(value, str):
        try:
            return briturn.parse_color(value)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
    if isinstance(value, (list, tuple)) and len(value) == 3:
        channels = [
            _int_value(channel, "color channel", 0, 255, required=True)
            for channel in value
        ]
        return (channels[0], channels[1], channels[2])
    raise RequestError("color must be a hex string, a colour name, or [r, g, b]")


def _discover_targets(
    hosts: Any, subnet: Any, timeout: float
) -> tuple[list[str] | None, list[briturn.Bulb]]:
    """Return explicit hosts, or discover bulbs when hosts is empty/None.

    Exactly one of the two return values is populated: ``hosts`` for an explicit
    target list, or ``bulbs`` for a discovery result.
    """
    raw_hosts = _normalize_hosts(hosts)
    subnet = _normalize_subnet(subnet)
    try:
        expanded = briturn.expand_hosts(raw_hosts, subnet)
    except briturn.BriturnError as exc:
        raise RequestError(str(exc)) from exc
    if expanded is not None:
        return expanded, []
    try:
        bulbs = briturn.discover_bulbs(subnet, scan_timeout=_scan_timeout(timeout))
    except briturn.BriturnError as exc:
        raise RequestError(str(exc)) from exc
    return None, bulbs


def _action_for(
    command: str, params: Mapping[str, Any], timeout: float
) -> Any:
    """Build the same per-host action callable the CLI's write path uses."""
    params = params or {}
    if not isinstance(params, dict):
        raise RequestError("params must be an object")
    if command in ("on", "off", "toggle"):
        namespace = argparse.Namespace(command=command, timeout=timeout)
    elif command == "color":
        if "color" not in params or params.get("color") is None:
            raise RequestError("color is required for the color command")
        namespace = argparse.Namespace(
            command="color",
            color=_rgb_value(params["color"]),
            brightness=_int_value(
                params.get("brightness"), "brightness", 1, 100, default=100
            ),
            timeout=timeout,
        )
    elif command == "white":
        namespace = argparse.Namespace(
            command="white",
            kelvin=_int_value(
                params.get("kelvin"),
                "kelvin",
                briturn.MIN_KELVIN,
                briturn.MAX_KELVIN,
                default=4000,
            ),
            brightness=_int_value(
                params.get("brightness"), "brightness", 1, 100, default=100
            ),
            timeout=timeout,
        )
    elif command == "brightness":
        namespace = argparse.Namespace(
            command="brightness",
            level=_int_value(
                params.get("level"), "level", 1, 100, required=True
            ),
            timeout=timeout,
        )
    elif command == "effect":
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise RequestError("name is required for the effect command")
        if name not in briturn.EFFECTS:
            available = ", ".join(briturn.EFFECTS)
            raise RequestError(f"unknown effect {name!r}; choose from: {available}")
        namespace = argparse.Namespace(
            command="effect",
            name=name,
            speed=_int_value(params.get("speed"), "speed", 0, 100, default=80),
            timeout=timeout,
        )
    else:  # pragma: no cover - api_action validates first
        raise RequestError(f"unknown command {command!r}")
    return briturn._make_action(namespace)


# ---------------------------------------------------------------------------
# API functions (also exercised directly by tests)
# ---------------------------------------------------------------------------


def api_meta() -> dict[str, Any]:
    return {
        "version": briturn.__version__,
        "effects": [
            {"name": name, "id": pattern}
            for name, pattern in briturn.EFFECTS.items()
        ],
        "kelvin": {"min": briturn.MIN_KELVIN, "max": briturn.MAX_KELVIN},
        "brightness": {"min": 1, "max": 100},
        "speed": {"min": 0, "max": 100},
    }


def api_discover(
    subnet: Any = None, timeout: Any = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    subnet = _normalize_subnet(subnet)
    timeout = _timeout_value(timeout)
    with REQUEST_LOCK:
        try:
            bulbs = briturn.discover_bulbs(subnet, scan_timeout=_scan_timeout(timeout))
        except briturn.BriturnError as exc:
            raise RequestError(str(exc)) from exc
    return {"bulbs": [briturn.bulb_to_dict(bulb) for bulb in bulbs]}


def api_status(
    hosts: Any = None,
    subnet: Any = None,
    timeout: Any = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Read states for explicit hosts, or discover and read all bulbs."""
    timeout = _timeout_value(timeout)
    with REQUEST_LOCK:
        explicit, bulbs = _discover_targets(hosts, subnet, timeout)
        errors: list[dict[str, str]] = []
        if explicit is None:
            if not bulbs:
                return {
                    "bulbs": [],
                    "errors": [
                        {
                            "host": "<discovery>",
                            "error": (
                                "no Briturn/Zengge bulbs found; check power/LAN "
                                "or pass a subnet"
                            ),
                        }
                    ],
                }
            return {
                "bulbs": [briturn.bulb_to_dict(bulb) for bulb in bulbs],
                "errors": [],
            }
        found: list[dict[str, Any]] = []
        for host in explicit:
            try:
                found.append(
                    briturn.bulb_to_dict(briturn.query_bulb(host, timeout=timeout))
                )
            except briturn.BriturnError as exc:
                errors.append({"host": host, "error": str(exc)})
    return {"bulbs": found, "errors": errors}


def api_action(
    command: Any,
    hosts: Any = None,
    subnet: Any = None,
    params: Any = None,
    timeout: Any = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Run one CLI-equivalent write command and return per-host results."""
    if not isinstance(command, str) or command not in ALLOWED_COMMANDS:
        raise RequestError(
            f"command must be one of: {', '.join(ALLOWED_COMMANDS)}"
        )
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise RequestError("params must be an object")
    timeout = _timeout_value(timeout)
    with REQUEST_LOCK:
        explicit, bulbs = _discover_targets(hosts, subnet, timeout)
        if explicit is None:
            if not bulbs:
                raise RequestError(
                    "no Briturn/Zengge bulbs found; check power/LAN or pass a subnet"
                )
            targets = [bulb.host for bulb in bulbs]
        else:
            targets = explicit
        action = _action_for(command, params, timeout)
        results: list[dict[str, Any]] = []
        for host in targets:
            try:
                extra = action(host) or {}
                entry: dict[str, Any] = {"host": host, "ok": True}
                if isinstance(extra, dict):
                    entry.update(extra)
                results.append(entry)
            except briturn.BriturnError as exc:
                results.append({"host": host, "ok": False, "error": str(exc)})
    return {
        "action": command,
        "ok": all(result["ok"] for result in results),
        "results": results,
    }


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------


class WebHandler(BaseHTTPRequestHandler):
    server_version = "BriturnWeb/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if getattr(self.server, "verbose", False):
            super().log_message(format, *args)

    # -- response helpers ---------------------------------------------------

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        cache: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_error_json(self, status: int, message: str, **extra: Any) -> None:
        payload: dict[str, Any] = {"error": message}
        payload.update(extra)
        self._send_json(status, payload)

    def _serve_static(self, path: str) -> None:
        if path in ("/", "/index.html"):
            name = "index.html"
        elif path.startswith("/static/"):
            name = path[len("/static/") :]
        else:
            self._send_bytes(404, b"Not found\n", "text/plain; charset=utf-8")
            return
        if not name or "\\" in name:
            self._send_bytes(404, b"Not found\n", "text/plain; charset=utf-8")
            return
        try:
            root = WEB_DIR.resolve()
            candidate = (WEB_DIR / name).resolve()
            if not candidate.is_relative_to(root) or not candidate.is_file():
                self._send_bytes(404, b"Not found\n", "text/plain; charset=utf-8")
                return
        except (OSError, ValueError):
            self._send_bytes(404, b"Not found\n", "text/plain; charset=utf-8")
            return
        body = candidate.read_bytes()
        content_type = CONTENT_TYPES.get(
            candidate.suffix.lower(), "application/octet-stream"
        )
        self._send_bytes(200, body, content_type, cache="no-cache")

    def _query_timeout(self, query: dict[str, list[str]]) -> float:
        values = query.get("timeout")
        raw = values[-1] if values else None
        default = float(getattr(self.server, "default_timeout", DEFAULT_TIMEOUT))
        return _timeout_value(raw, default=default)

    def _query_subnet(self, query: dict[str, list[str]]) -> str | None:
        values = query.get("subnet")
        raw = values[-1] if values else None
        if raw is not None and raw == "":
            raw = None
        if raw is None:
            raw = getattr(self.server, "default_subnet", None)
        return _normalize_subnet(raw)

    def _query_hosts(self, query: dict[str, list[str]]) -> str | None:
        values = query.get("hosts")
        if not values:
            return None
        joined = ",".join(values)
        return joined or None

    # -- routing ------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        try:
            self._handle_get()
        except RequestError as exc:
            self._send_error_json(400, str(exc))
        except Exception as exc:  # keep the UI usable on unexpected errors
            self._send_error_json(500, f"internal server error: {exc}")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def _handle_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/meta":
            self._send_json(200, api_meta())
            return
        if path == "/api/status":
            query = parse_qs(parsed.query, keep_blank_values=True)
            payload = api_status(
                hosts=self._query_hosts(query),
                subnet=self._query_subnet(query),
                timeout=self._query_timeout(query),
            )
            self._send_json(200, payload)
            return
        if path == "/api/discover":
            query = parse_qs(parsed.query, keep_blank_values=True)
            payload = api_discover(
                subnet=self._query_subnet(query),
                timeout=self._query_timeout(query),
            )
            self._send_json(200, payload)
            return
        if path.startswith("/api/"):
            self._send_error_json(404, "unknown API endpoint")
            return
        self._serve_static(path)

    def do_POST(self) -> None:  # noqa: N802
        try:
            self._handle_post()
        except RequestError as exc:
            self._send_error_json(400, str(exc), ok=False)
        except Exception as exc:
            self._send_error_json(500, f"internal server error: {exc}", ok=False)

    def _handle_post(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/action":
            self._send_error_json(404, "unknown API endpoint", ok=False)
            return
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            raise RequestError("Content-Length header is required")
        try:
            length = int(length_header)
        except ValueError as exc:
            raise RequestError("invalid Content-Length") from exc
        if length < 0:
            raise RequestError("invalid Content-Length")
        if length > MAX_BODY_BYTES:
            self._send_error_json(413, "request body is too large", ok=False)
            return
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RequestError("request body must be valid JSON") from exc
        if not isinstance(data, dict):
            raise RequestError("request body must be a JSON object")
        subnet = data.get("subnet")
        if subnet is None or subnet == "":
            subnet = getattr(self.server, "default_subnet", None)
        timeout = data.get("timeout")
        if timeout is None:
            timeout = getattr(self.server, "default_timeout", DEFAULT_TIMEOUT)
        payload = api_action(
            command=data.get("command"),
            hosts=data.get("hosts"),
            subnet=subnet,
            params=data.get("params"),
            timeout=timeout,
        )
        self._send_json(200, payload)


def make_server(
    bind: str = "127.0.0.1",
    port: int = 0,
    *,
    subnet: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    verbose: bool = False,
) -> ThreadingHTTPServer:
    """Create (but do not start) a server; useful for tests with port 0."""

    class Handler(WebHandler):
        pass

    server = ThreadingHTTPServer((bind, port), Handler)
    server.daemon_threads = True
    server.default_subnet = subnet  # type: ignore[attr-defined]
    server.default_timeout = timeout  # type: ignore[attr-defined]
    server.verbose = verbose  # type: ignore[attr-defined]
    return server


def _lan_ip() -> str | None:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # UDP connect does not send packets; it only asks the OS for a route.
            sock.connect(("8.8.8.8", 80))
            address = sock.getsockname()[0]
        finally:
            sock.close()
    except OSError:
        return None
    return None if address.startswith("127.") else address


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port must be an integer") from exc
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 0 and 65535")
    return port


def _timeout_arg(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("timeout must be a number") from exc
    if not 0 < number <= 30:
        raise argparse.ArgumentTypeError("timeout must be greater than 0 and at most 30")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Serve a local web UI for Briturn/Zengge smart bulbs. "
            "No cloud account or third-party packages are needed."
        )
    )
    parser.add_argument(
        "--bind",
        default=DEFAULT_BIND,
        help=(
            f"interface to listen on (default: {DEFAULT_BIND}; use 127.0.0.1 "
            "for this PC only)"
        ),
    )
    parser.add_argument(
        "--port", type=_port, default=DEFAULT_PORT, help=f"TCP port (default: {DEFAULT_PORT})"
    )
    parser.add_argument(
        "--subnet",
        default=None,
        help="LAN subnet to scan when the browser does not send one, e.g. 192.168.1.0/24",
    )
    parser.add_argument(
        "--timeout",
        type=_timeout_arg,
        default=DEFAULT_TIMEOUT,
        help=f"bulb network timeout in seconds (default: {DEFAULT_TIMEOUT:g})",
    )
    parser.add_argument(
        "--verbose", action="store_true", help="log each HTTP request to stderr"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        server = make_server(
            args.bind,
            args.port,
            subnet=args.subnet,
            timeout=args.timeout,
            verbose=args.verbose,
        )
    except OSError as exc:
        print(f"error: could not listen on {args.bind}:{args.port}: {exc}", file=sys.stderr)
        return 1

    port = server.server_address[1]
    print(f"Briturn Control web app listening on http://{args.bind}:{port}/")
    if args.bind in ("0.0.0.0", "::", ""):
        print(f"  This PC:   http://127.0.0.1:{port}/")
        ip = _lan_ip()
        if ip:
            print(f"  Phone/LAN: http://{ip}:{port}/")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
