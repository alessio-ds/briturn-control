#!/usr/bin/env python3
"""Local control of Briturn / Surplife (JM Zengge) Wi-Fi smart bulbs.

The bulbs speak the "Zengge 2014" protocol on TCP port 5577.  This tool talks
to them directly over the LAN -- no cloud account, no iPhone app, no third-party
Python packages.  It was written and tested against the two model-0x35
RGB+WW+CW bulbs on this machine's network.

Typical use:
    ./briturn.py discover
    ./briturn.py status
    ./briturn.py on --host 39
    ./briturn.py color '#ff8800' --brightness 60
    ./briturn.py white --kelvin 3000 --brightness 40
    ./briturn.py brightness 30
    ./briturn.py effect colorloop --speed 80
    ./briturn.py off

Protocol references: vikstrous/zengge-lightcontrol, Danielhiversen/flux_led,
jamesrom/ha-briturn, mufl1/ha-briturn-lights.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Sequence

__version__ = "1.0.0"

PORT = 5577

# Zengge 2014 protocol constants.
CMD_POWER = 0x71
CMD_COLOR = 0x31
CMD_EFFECT = 0x61
CMD_QUERY = 0x81
POWER_ON = 0x23
POWER_OFF = 0x24
MASK_RGB_ONLY = 0xF0
MASK_WHITE_ONLY = 0x0F
PERSIST = 0x0F
MODE_FLAG_RGB = 0xF0
MODE_FLAG_WHITE = 0x0F

MIN_KELVIN = 2700
MAX_KELVIN = 6500
DEFAULT_WHITE_KELVIN = 4000

# A bulb query returns exactly 14 bytes.  Writes are not acknowledged, and the
# firmware takes roughly 1.5-2 s to apply and report a new state; waiting 2 s
# before querying is reliable in practice.
QUERY_LEN = 14
WAIT_SETTLE_SECONDS = 2.0
DEFAULT_TIMEOUT = 3.0
SCAN_WORKERS = 128
SCAN_TIMEOUT = 0.65
MAX_SCAN_ADDRESSES = 1024  # /22

# Built-in effects on model 0x35 (20 presets, ids 0x25-0x38).  The frame is
# 0x61 <id> <delay> 0x0F + checksum; delay 1-31, 1 = fastest.  The same ids
# and frame layout are used by flux_led for this model.
EFFECTS: dict[str, int] = {
    "colorloop": 0x25,
    "red_fade": 0x26,
    "green_fade": 0x27,
    "blue_fade": 0x28,
    "yellow_fade": 0x29,
    "cyan_fade": 0x2A,
    "purple_fade": 0x2B,
    "white_fade": 0x2C,
    "red_green_cross_fade": 0x2D,
    "red_blue_cross_fade": 0x2E,
    "green_blue_cross_fade": 0x2F,
    "colorstrobe": 0x30,
    "red_strobe": 0x31,
    "green_strobe": 0x32,
    "blue_strobe": 0x33,
    "yellow_strobe": 0x34,
    "cyan_strobe": 0x35,
    "purple_strobe": 0x36,
    "white_strobe": 0x37,
    "colorjump": 0x38,
}
EFFECT_NAMES: dict[int, str] = {pattern: name for name, pattern in EFFECTS.items()}

COLOR_NAMES: dict[str, tuple[int, int, int]] = {
    "red": (255, 0, 0),
    "orange": (255, 128, 0),
    "yellow": (255, 220, 0),
    "green": (0, 255, 0),
    "cyan": (0, 255, 255),
    "blue": (0, 0, 255),
    "purple": (128, 0, 255),
    "pink": (255, 64, 160),
    "white": (255, 255, 255),
}


class BriturnError(Exception):
    """A bulb could not be reached, or replied with something unexpected."""


# ---------------------------------------------------------------------------
# Protocol frames and state parsing
# ---------------------------------------------------------------------------


def checksum(data: bytes) -> int:
    """Return the 8-bit sum-of-prior-bytes checksum used by the protocol."""
    return sum(data) & 0xFF


def make_frame(*parts: int) -> bytes:
    """Build a frame from body bytes, appending the protocol checksum."""
    body = bytes(parts)
    return body + bytes([checksum(body)])


def power_frame(on: bool) -> bytes:
    return make_frame(CMD_POWER, POWER_ON if on else POWER_OFF, 0xF0)


def query_frame() -> bytes:
    return make_frame(CMD_QUERY, 0x8A, 0x8B)


def rgb_frame(r: int, g: int, b: int) -> bytes:
    r, g, b = (max(0, min(255, int(v))) for v in (r, g, b))
    return make_frame(CMD_COLOR, r, g, b, 0x00, 0x00, MASK_RGB_ONLY, PERSIST)


def cct_frame(ww: int, cw: int) -> bytes:
    ww, cw = (max(0, min(255, int(v))) for v in (ww, cw))
    return make_frame(CMD_COLOR, 0x00, 0x00, 0x00, ww, cw, MASK_WHITE_ONLY, PERSIST)


def speed_to_delay(speed: int) -> int:
    """Map a UI speed 0-100 (higher = faster) to the wire delay byte 1-31."""
    speed = max(0, min(100, int(speed)))
    return int((100 - speed) * 30 / 100) + 1


def effect_frame(pattern: int, speed: int = 80) -> bytes:
    """Build a built-in effect frame: 61 <id> <delay> 0F <checksum>."""
    if pattern not in EFFECT_NAMES:
        raise ValueError(f"unknown effect id 0x{pattern:02x}")
    return make_frame(CMD_EFFECT, pattern, speed_to_delay(speed), 0x0F)


def effect_name(pattern: int) -> str | None:
    return EFFECT_NAMES.get(pattern)


@dataclass(frozen=True)
class BulbState:
    """Decoded reply to a 0x81 0x8A 0x8B state query."""

    model: int
    is_on: bool
    rgb: tuple[int, int, int]
    ww: int
    cw: int
    mode: str  # "rgb" or "white"
    mode_bytes: bytes  # query bytes [3:6], not needed for control
    raw: bytes

    @property
    def brightness(self) -> int:
        """0-255 brightness proxy, following the Home Assistant integrations."""
        if self.mode == "rgb":
            return max(self.rgb)
        return min(255, self.ww + self.cw)

    @property
    def brightness_percent(self) -> int:
        return int(round(self.brightness * 100 / 255))

    @property
    def kelvin(self) -> int | None:
        """Approximate colour temperature for a white-mode state."""
        if self.mode != "white":
            return None
        total = self.ww + self.cw
        if total <= 0:
            return None
        cool_ratio = self.cw / total
        return int(round(MIN_KELVIN + cool_ratio * (MAX_KELVIN - MIN_KELVIN)))

    @property
    def effect(self) -> int | None:
        """Effect id (0x25-0x38) when a built-in effect is running, else None."""
        return self.raw[3] if self.raw[3] != 0x61 else None


def parse_state(resp: bytes) -> BulbState | None:
    """Decode a 14-byte query reply, validating its checksum and fields.

    Layout: [0]=0x81 [1]=model [2]=power(0x23/0x24) [3:6]=mode/speed
            [6]=R [7]=G [8]=B [9]=WW [10]=version [11]=CW [12]=mode flag
            [13]=checksum
    """
    if len(resp) < QUERY_LEN or resp[0] != 0x81:
        return None
    resp = resp[:QUERY_LEN]
    if resp[13] != checksum(resp[:13]):
        return None
    if resp[2] not in (POWER_ON, POWER_OFF):
        return None
    if resp[12] not in (MODE_FLAG_RGB, MODE_FLAG_WHITE):
        return None
    mode = "rgb" if resp[12] == MODE_FLAG_RGB else "white"
    return BulbState(
        model=resp[1],
        is_on=resp[2] == POWER_ON,
        rgb=(resp[6], resp[7], resp[8]),
        ww=resp[9],
        cw=resp[11],
        mode=mode,
        mode_bytes=bytes(resp[3:6]),
        raw=bytes(resp),
    )


# ---------------------------------------------------------------------------
# Colour / brightness conversions
# ---------------------------------------------------------------------------


def clamp(value: int, low: int = 0, high: int = 255) -> int:
    return max(low, min(high, int(value)))


def kelvin_to_ww_cw(kelvin: int, brightness: int) -> tuple[int, int]:
    """Map a Kelvin colour temperature and 0-255 brightness to warm/cool levels.

    The two channels are split so that ww + cw equals the requested combined
    white brightness; 2700 K is warm-only and 6500 K is cool-only.
    """
    kelvin = clamp(kelvin, MIN_KELVIN, MAX_KELVIN)
    brightness = clamp(brightness, 0, 255)
    cool_ratio = (kelvin - MIN_KELVIN) / (MAX_KELVIN - MIN_KELVIN)
    warm = int(round(brightness * (1 - cool_ratio)))
    warm = clamp(warm, 0, brightness)
    return warm, brightness - warm


def ww_cw_to_kelvin(ww: int, cw: int) -> int:
    """Map warm/cool levels back to an approximate Kelvin value."""
    ww, cw = clamp(ww), clamp(cw)
    total = ww + cw
    if total <= 0:
        return DEFAULT_WHITE_KELVIN
    cool_ratio = cw / total
    return int(round(MIN_KELVIN + cool_ratio * (MAX_KELVIN - MIN_KELVIN)))


def scale_rgb(rgb: tuple[int, int, int], brightness: int) -> tuple[int, int, int]:
    """Scale an RGB colour by a 0-255 brightness value."""
    factor = clamp(brightness, 0, 255) / 255.0
    return tuple(
        int(round(clamp(channel) * factor)) for channel in rgb
    )  # type: ignore[return-value]


def unscale_rgb(rgb: tuple[int, int, int], brightness: int) -> tuple[int, int, int]:
    """Recover the unscaled RGB colour from a brightness-scaled readback."""
    if brightness <= 0:
        return (0, 0, 0)
    return tuple(
        clamp(int(round(channel * 255 / brightness))) for channel in rgb
    )  # type: ignore[return-value]


def parse_color(value: str) -> tuple[int, int, int]:
    """Parse '#RRGGBB', 'RRGGBB', '#RGB', 'r,g,b', or a basic colour name."""
    text = value.strip().lower()
    if not text:
        raise ValueError("empty colour")
    if text in COLOR_NAMES:
        return COLOR_NAMES[text]
    if text.startswith("#"):
        text = text[1:]
    if re.fullmatch(r"[0-9a-f]{6}", text):
        return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
    if re.fullmatch(r"[0-9a-f]{3}", text):
        return (int(text[0] * 2, 16), int(text[1] * 2, 16), int(text[2] * 2, 16))
    if "," in text:
        parts = [part.strip() for part in text.split(",")]
        if len(parts) == 3:
            try:
                channels = tuple(int(part, 10) for part in parts)
            except ValueError:
                channels = ()
            if len(channels) == 3 and all(0 <= c <= 255 for c in channels):
                return channels  # type: ignore[return-value]
    raise ValueError(
        f"invalid colour {value!r}; use #RRGGBB, 'r,g,b', or a name like 'red'"
    )


def format_color(rgb: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


# ---------------------------------------------------------------------------
# Network transport
# ---------------------------------------------------------------------------


def _recv_exact(sock: socket.socket, count: int, timeout: float) -> bytes:
    chunks: list[bytes] = []
    remaining = count
    deadline = time.monotonic() + timeout
    while remaining > 0:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("timed out reading the reply")
        sock.settimeout(left)
        chunk = sock.recv(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _exchange_once(
    host: str, port: int, payload: bytes, read_bytes: int, timeout: float
) -> bytes:
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(payload)
            if read_bytes <= 0:
                return b""
            return _recv_exact(sock, read_bytes, timeout)
    except OSError as exc:
        detail = str(exc) or exc.__class__.__name__
        raise BriturnError(f"could not talk to {host}:{port}: {detail}") from exc


def _exchange(
    host: str,
    port: int,
    payload: bytes,
    *,
    read_bytes: int = 0,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = 1,
) -> bytes:
    """Send a frame, retrying a transient connection error.

    Commands are idempotent, so resending after a failed connection is safe.
    """
    last: BriturnError | None = None
    for attempt in range(retries + 1):
        try:
            return _exchange_once(host, port, payload, read_bytes, timeout)
        except BriturnError as exc:
            last = exc
            if attempt < retries:
                time.sleep(0.15 * (attempt + 1))
    assert last is not None
    raise last


def query_state(host: str, timeout: float = DEFAULT_TIMEOUT, port: int = PORT) -> BulbState:
    """Query a bulb's current state, retrying a missing or malformed reply."""
    last = b""
    for attempt in range(2):
        try:
            resp = _exchange(
                host, port, query_frame(), read_bytes=QUERY_LEN, timeout=timeout, retries=0
            )
        except BriturnError:
            if attempt == 0:
                time.sleep(0.15)
                continue
            raise
        state = parse_state(resp)
        if state is not None:
            return state
        last = resp
        if attempt == 0:
            time.sleep(0.2)
    detail = last.hex(" ") if last else "<empty>"
    raise BriturnError(f"{host}: unexpected state reply: {detail}")


def set_power(host: str, on: bool, timeout: float = DEFAULT_TIMEOUT, port: int = PORT) -> None:
    """Send a power command.  Writes are not acknowledged by the bulb."""
    _exchange(host, port, power_frame(on), timeout=timeout)


def set_rgb(
    host: str,
    r: int,
    g: int,
    b: int,
    timeout: float = DEFAULT_TIMEOUT,
    port: int = PORT,
) -> None:
    """Set an RGB colour and make sure the bulb is powered on.

    On this firmware the colour frame already turns the bulb on; the explicit
    power-on frame follows the known-good Home Assistant implementations and
    also covers variants that need it.
    """
    _exchange(host, port, rgb_frame(r, g, b), timeout=timeout)
    _exchange(host, port, power_frame(True), timeout=timeout)


def set_cct(
    host: str,
    ww: int,
    cw: int,
    timeout: float = DEFAULT_TIMEOUT,
    port: int = PORT,
) -> None:
    """Set warm/cool white levels and make sure the bulb is powered on."""
    _exchange(host, port, cct_frame(ww, cw), timeout=timeout)
    _exchange(host, port, power_frame(True), timeout=timeout)


def set_effect(
    host: str,
    pattern: int,
    speed: int = 80,
    timeout: float = DEFAULT_TIMEOUT,
    port: int = PORT,
) -> None:
    """Start a built-in effect.  The effect frame itself powers the bulb on.

    Stop it with an RGB or CCT command (``set_rgb``/``set_cct``).  On this
    firmware the first stop frame can occasionally be ignored while the
    effect is cycling; sending it again normally succeeds.
    """
    _exchange(host, port, effect_frame(pattern, speed), timeout=timeout)


def _run_ip(*args: str) -> str:
    try:
        proc = subprocess.run(
            ["ip", *args], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise BriturnError(f"could not run 'ip': {exc}") from exc
    return proc.stdout


def lookup_mac(host: str) -> str | None:
    """Best-effort Wi-Fi MAC lookup from the kernel neighbour table."""
    try:
        out = _run_ip("-4", "neigh", "show", host)
    except BriturnError:
        return None
    match = re.search(r"lladdr\s+([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})", out)
    return match.group(1).lower() if match else None


# ---------------------------------------------------------------------------
# Discovery and target selection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Bulb:
    host: str
    state: BulbState
    mac: str | None = None


def _scan_network(network: ipaddress.IPv4Network, own_ip: str) -> ipaddress.IPv4Network:
    """Keep a scan to at most /22; larger LANs scan the local /24."""
    if network.num_addresses > MAX_SCAN_ADDRESSES:
        return ipaddress.ip_network(f"{own_ip}/24", strict=False)
    return network


def default_scan_networks() -> list[ipaddress.IPv4Network]:
    """Work out which local IPv4 network(s) to sweep for bulbs.

    Prefers the interface used by the default route, so Docker bridges,
    Tailscale, and other virtual interfaces are not scanned unnecessarily.
    """
    route = _run_ip("-4", "route", "show", "default")
    dev = src = None
    for line in route.splitlines():
        tokens = line.split()
        if "dev" in tokens:
            dev = tokens[tokens.index("dev") + 1]
        if "src" in tokens:
            src = tokens[tokens.index("src") + 1]
        if dev and src:
            break

    if dev and src:
        out = _run_ip("-4", "-o", "addr", "show", "dev", dev, "scope", "global")
        match = re.search(re.escape(src) + r"/(\d+)", out)
        if match:
            network = ipaddress.ip_network(f"{src}/{match.group(1)}", strict=False)
            return [_scan_network(network, src)]

    # Fallback: every global IPv4 address, skipping Tailscale/CGNAT ranges.
    cgnat = ipaddress.ip_network("100.64.0.0/10")
    networks: list[ipaddress.IPv4Network] = []
    for line in _run_ip("-4", "-o", "addr", "show", "scope", "global").splitlines():
        match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", line)
        if not match:
            continue
        address = ipaddress.ip_address(match.group(1))
        if address.is_loopback or address.is_link_local or address in cgnat:
            continue
        network = _scan_network(
            ipaddress.ip_network(f"{match.group(1)}/{match.group(2)}", strict=False),
            match.group(1),
        )
        if network not in networks:
            networks.append(network)
    if not networks:
        raise BriturnError(
            "could not determine the local LAN subnet; pass --subnet (e.g. 192.168.1.0/24)"
        )
    return networks


def _scan_networks(subnet: str | None) -> list[ipaddress.IPv4Network]:
    if subnet:
        try:
            network = ipaddress.ip_network(subnet, strict=False)
        except ValueError as exc:
            raise BriturnError(f"invalid --subnet {subnet!r}: {exc}") from exc
        if network.version != 4:
            raise BriturnError("--subnet must be an IPv4 network")
        if network.num_addresses > MAX_SCAN_ADDRESSES:
            raise BriturnError(
                f"--subnet {network} is too large; use /22 or smaller (max 1022 hosts)"
            )
        return [network]
    return default_scan_networks()


def probe_bulb(host: str, timeout: float = SCAN_TIMEOUT, port: int = PORT) -> Bulb | None:
    """Return a Bulb if 'host' answers the state query, otherwise None."""
    try:
        resp = _exchange(
            host, port, query_frame(), read_bytes=QUERY_LEN, timeout=timeout, retries=0
        )
    except BriturnError:
        return None
    state = parse_state(resp)
    if state is None:
        return None
    return Bulb(host=host, state=state, mac=lookup_mac(host))


def discover_bulbs(
    subnet: str | None = None,
    scan_timeout: float = SCAN_TIMEOUT,
    port: int = PORT,
) -> list[Bulb]:
    """Sweep the LAN for devices that speak the Zengge query protocol."""
    hosts: list[str] = []
    for network in _scan_networks(subnet):
        hosts.extend(str(host) for host in network.hosts())
    if not hosts:
        return []

    def probe(host: str) -> Bulb | None:
        return probe_bulb(host, timeout=scan_timeout, port=port)

    found: list[Bulb] = []
    with ThreadPoolExecutor(max_workers=min(SCAN_WORKERS, len(hosts))) as pool:
        for bulb in pool.map(probe, hosts):
            if bulb is not None:
                found.append(bulb)
    return sorted(found, key=lambda bulb: ipaddress.ip_address(bulb.host))


def query_bulb(host: str, timeout: float = DEFAULT_TIMEOUT) -> Bulb:
    state = query_state(host, timeout=timeout)
    return Bulb(host=host, state=state, mac=lookup_mac(host))


def _base_prefix(subnet: str | None) -> str | None:
    """First three octets, used to expand the short '--host 39' form."""
    if subnet:
        try:
            network = ipaddress.ip_network(subnet, strict=False)
        except ValueError as exc:
            raise BriturnError(f"invalid --subnet {subnet!r}: {exc}") from exc
        if network.version != 4:
            raise BriturnError("--subnet must be an IPv4 network")
        return ".".join(str(network.network_address).split(".")[:3])
    try:
        networks = default_scan_networks()
    except BriturnError:
        return None
    if not networks:
        return None
    return ".".join(str(networks[0].network_address).split(".")[:3])


def expand_hosts(
    values: Sequence[str] | None, subnet: str | None = None
) -> list[str] | None:
    """Expand --host values.  Returns None when the caller wants discovery."""
    if not values:
        return None
    tokens: list[str] = []
    for value in values:
        tokens.extend(part for part in re.split(r"[,;\s]+", value.strip()) if part)
    if not tokens:
        return None
    if any(token.lower() in ("all", "*") for token in tokens):
        return None

    base_prefix: str | None = None
    hosts: list[str] = []
    for token in tokens:
        candidate = token
        if candidate.startswith("."):
            candidate = candidate[1:]
        if re.fullmatch(r"\d{1,3}", candidate):
            octet = int(candidate)
            if not 1 <= octet <= 254:
                raise BriturnError(f"last octet must be 1-254, got {token!r}")
            if base_prefix is None:
                base_prefix = _base_prefix(subnet)
            if base_prefix is None:
                raise BriturnError(
                    f"cannot expand short host {token!r}; use the full IP or --subnet"
                )
            host = f"{base_prefix}.{octet}"
        else:
            try:
                host = str(ipaddress.IPv4Address(candidate))
            except ValueError as exc:
                raise BriturnError(
                    f"invalid host {token!r}; expected an IPv4 address or last octet"
                ) from exc
        if host not in hosts:
            hosts.append(host)
    return hosts


def target_hosts(args: argparse.Namespace) -> list[str]:
    """Resolve --host values, or discover all bulbs when none were given."""
    hosts = expand_hosts(args.host, args.subnet)
    if hosts is not None:
        return hosts
    bulbs = discover_bulbs(args.subnet, scan_timeout=_scan_timeout_for(args))
    if not bulbs:
        raise BriturnError(
            "no Briturn/Zengge bulbs found on the LAN; pass --host or --subnet"
        )
    return [bulb.host for bulb in bulbs]


# ---------------------------------------------------------------------------
# Output formatting
# ---------------------------------------------------------------------------


def bulb_to_dict(bulb: Bulb) -> dict[str, Any]:
    state = bulb.state
    data: dict[str, Any] = {
        "host": bulb.host,
        "mac": bulb.mac,
        "model": f"0x{state.model:02x}",
        "power": "on" if state.is_on else "off",
        "is_on": state.is_on,
        "mode": state.mode,
        "brightness": state.brightness,
        "brightness_percent": state.brightness_percent,
    }
    if state.effect is not None:
        data["effect"] = {
            "id": state.effect,
            "name": effect_name(state.effect) or "unknown",
        }
    if state.mode == "rgb":
        data["rgb"] = list(state.rgb)
        data["color"] = format_color(state.rgb)
    else:
        data["kelvin"] = state.kelvin
        data["ww"] = state.ww
        data["cw"] = state.cw
    data["mode_bytes"] = state.mode_bytes.hex(" ")
    data["raw"] = state.raw.hex(" ")
    return data


def format_bulb(bulb: Bulb) -> str:
    state = bulb.state
    parts = [bulb.host]
    if bulb.mac:
        parts.append(f"mac={bulb.mac}")
    parts.append(f"model=0x{state.model:02x}")
    parts.append("power=ON" if state.is_on else "power=OFF")
    if state.effect is not None:
        parts.append(f"effect={effect_name(state.effect) or '?'}(0x{state.effect:02x})")
    parts.append(f"mode={state.mode}")
    if state.mode == "rgb":
        parts.append(f"rgb=({state.rgb[0]},{state.rgb[1]},{state.rgb[2]})")
        parts.append(f"brightness={state.brightness}/255 ({state.brightness_percent}%)")
    else:
        kelvin = f"{state.kelvin}K" if state.kelvin is not None else "?"
        parts.append(f"cct={kelvin}")
        parts.append(f"brightness={state.brightness}/255 ({state.brightness_percent}%)")
        parts.append(f"ww={state.ww}")
        parts.append(f"cw={state.cw}")
    return "  ".join(parts)


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2))


# ---------------------------------------------------------------------------
# Command implementations
# ---------------------------------------------------------------------------


def cmd_discover(args: argparse.Namespace) -> int:
    try:
        bulbs = discover_bulbs(args.subnet, scan_timeout=_scan_timeout_for(args))
    except BriturnError as exc:
        if args.json:
            _print_json(
                {
                    "bulbs": [],
                    "errors": [
                        {"host": args.subnet or "<discovery>", "error": str(exc)}
                    ],
                }
            )
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
    if not bulbs:
        message = (
            "no Briturn/Zengge bulbs found; check that the bulbs are powered on "
            "and on the same LAN, or pass --subnet"
        )
        if args.json:
            _print_json(
                {
                    "bulbs": [],
                    "errors": [
                        {"host": args.subnet or "<discovery>", "error": message}
                    ],
                }
            )
        else:
            print(f"error: {message}", file=sys.stderr)
        return 1
    if args.json:
        _print_json({"bulbs": [bulb_to_dict(bulb) for bulb in bulbs]})
    else:
        for bulb in bulbs:
            print(format_bulb(bulb))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    try:
        hosts = expand_hosts(args.host, args.subnet)
    except BriturnError as exc:
        if args.json:
            _print_json(
                {
                    "bulbs": [],
                    "errors": [
                        {
                            "host": (
                                ",".join(args.host)
                                if args.host
                                else (args.subnet or "<arguments>")
                            ),
                            "error": str(exc),
                        }
                    ],
                }
            )
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
    bulbs: list[Bulb] = []
    errors: list[tuple[str, str]] = []
    if hosts is None:
        try:
            bulbs = discover_bulbs(args.subnet, scan_timeout=_scan_timeout_for(args))
        except BriturnError as exc:
            errors.append(("<discovery>", str(exc)))
        if not bulbs and not errors:
            errors.append(
                (
                    "<discovery>",
                    "no Briturn/Zengge bulbs found; check power/LAN or pass --subnet",
                )
            )
    else:
        for host in hosts:
            try:
                bulbs.append(query_bulb(host, timeout=args.timeout))
            except BriturnError as exc:
                errors.append((host, str(exc)))

    if args.json:
        _print_json(
            {
                "bulbs": [bulb_to_dict(bulb) for bulb in bulbs],
                "errors": [{"host": host, "error": error} for host, error in errors],
            }
        )
    else:
        for bulb in bulbs:
            print(format_bulb(bulb))
        for host, error in errors:
            if host == "<discovery>":
                print(f"error: {error}", file=sys.stderr)
            else:
                print(f"{host}: error: {error}", file=sys.stderr)
    return 1 if errors or not bulbs else 0


def _scan_timeout_for(args: argparse.Namespace) -> float:
    return min(SCAN_TIMEOUT, max(0.25, args.timeout))


def _make_action(args: argparse.Namespace) -> Callable[[str], dict[str, Any]]:
    command = args.command
    timeout = args.timeout

    if command == "on":
        def action(host: str) -> dict[str, Any]:
            set_power(host, True, timeout=timeout)
            return {"message": "power ON sent"}

        return action

    if command == "off":
        def action(host: str) -> dict[str, Any]:
            set_power(host, False, timeout=timeout)
            return {"message": "power OFF sent"}

        return action

    if command == "toggle":
        def action(host: str) -> dict[str, Any]:
            state = query_state(host, timeout=timeout)
            new_on = not state.is_on
            set_power(host, new_on, timeout=timeout)
            return {
                "message": f"was {'ON' if state.is_on else 'OFF'}; toggled {'ON' if new_on else 'OFF'}",
                "toggled_to": "on" if new_on else "off",
            }

        return action

    if command == "color":
        rgb = args.color
        brightness = int(round(args.brightness * 255 / 100))
        scaled = scale_rgb(rgb, brightness)
        color_text = format_color(rgb)

        def action(host: str) -> dict[str, Any]:
            set_rgb(host, *scaled, timeout=timeout)
            return {
                "message": (
                    f"RGB {color_text} at {args.brightness}% sent "
                    f"(channels={scaled[0]},{scaled[1]},{scaled[2]})"
                )
            }

        return action

    if command == "white":
        kelvin = args.kelvin
        brightness = int(round(args.brightness * 255 / 100))
        ww, cw = kelvin_to_ww_cw(kelvin, brightness)

        def action(host: str) -> dict[str, Any]:
            set_cct(host, ww, cw, timeout=timeout)
            return {
                "message": (
                    f"white {kelvin}K at {args.brightness}% sent "
                    f"(ww={ww}, cw={cw})"
                )
            }

        return action

    if command == "effect":
        name = args.name
        pattern = EFFECTS[name]
        speed = args.speed

        def action(host: str) -> dict[str, Any]:
            set_effect(host, pattern, speed, timeout=timeout)
            return {
                "message": (
                    f"effect {name} (0x{pattern:02x}) at speed {speed}% sent; "
                    "use 'white' or 'color' to return to static light"
                )
            }

        return action

    if command == "brightness":
        level = args.level
        brightness = int(round(level * 255 / 100))

        def action(host: str) -> dict[str, Any]:
            state = query_state(host, timeout=timeout)
            prefix = "" if state.is_on else "turned on at "
            if state.mode == "rgb":
                peak = max(state.rgb)
                if peak == 0:
                    ww, cw = kelvin_to_ww_cw(DEFAULT_WHITE_KELVIN, brightness)
                    set_cct(host, ww, cw, timeout=timeout)
                    return {
                        "message": (
                            f"{prefix}brightness {level}% sent as white "
                            f"{DEFAULT_WHITE_KELVIN}K (current RGB was black; ww={ww}, cw={cw})"
                        )
                    }
                base = unscale_rgb(state.rgb, peak)
                scaled = scale_rgb(base, brightness)
                set_rgb(host, *scaled, timeout=timeout)
                return {
                    "message": (
                        f"{prefix}brightness {level}% sent "
                        f"(preserved RGB {format_color(base)}; channels={scaled[0]},{scaled[1]},{scaled[2]})"
                    )
                }
            kelvin = state.kelvin or DEFAULT_WHITE_KELVIN
            ww, cw = kelvin_to_ww_cw(kelvin, brightness)
            set_cct(host, ww, cw, timeout=timeout)
            return {
                "message": (
                    f"{prefix}brightness {level}% sent "
                    f"(preserved white {kelvin}K; ww={ww}, cw={cw})"
                )
            }

        return action

    raise AssertionError(f"unhandled command: {command}")


def cmd_write(args: argparse.Namespace) -> int:
    action = _make_action(args)
    try:
        hosts = target_hosts(args)
    except BriturnError as exc:
        if args.json:
            _print_json({"action": args.command, "ok": False, "error": str(exc), "results": []})
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1

    results: list[dict[str, Any]] = []
    pending: list[tuple[str, dict[str, Any]]] = []
    failed = False

    # Phase 1: send commands.  Do not sleep between bulbs.
    for host in hosts:
        try:
            outcome = action(host)
            entry: dict[str, Any] = {"host": host, "ok": True, **outcome}
            results.append(entry)
            pending.append((host, entry))
        except BriturnError as exc:
            failed = True
            if not args.json:
                print(f"{host}: error: {exc}", file=sys.stderr)
            results.append({"host": host, "ok": False, "error": str(exc)})

    # Phase 2: optional confirmation.  The firmware settles in ~2 s.
    if args.wait and pending:
        time.sleep(args.wait)
        for host, entry in pending:
            try:
                bulb = query_bulb(host, timeout=args.timeout)
            except BriturnError as exc:
                entry["state_error"] = str(exc)
                entry["message"] = f"{entry['message']}; state check failed: {exc}"
                failed = True
            else:
                entry["state"] = bulb_to_dict(bulb)
                entry["message"] = f"{entry['message']}; confirmed {format_bulb(bulb)}"

    if args.json:
        _print_json({"action": args.command, "ok": not failed, "results": results})
    else:
        for entry in results:
            if entry.get("ok"):
                print(f"{entry['host']}: {entry['message']}")
    return 1 if failed else 0


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


def _positive_timeout(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("timeout must be a number") from exc
    if not 0 < number <= 30:
        raise argparse.ArgumentTypeError("timeout must be greater than 0 and at most 30")
    return number


def _wait_seconds(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("wait must be a number of seconds") from exc
    if not 0 <= number <= 30:
        raise argparse.ArgumentTypeError("wait must be between 0 and 30 seconds")
    return number


def _percent(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("brightness must be an integer from 1 to 100") from exc
    if not 1 <= number <= 100:
        raise argparse.ArgumentTypeError(
            "brightness must be between 1 and 100 (use 'off' to turn the bulb off)"
        )
    return number


def _speed_percent(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("speed must be an integer from 0 to 100") from exc
    if not 0 <= number <= 100:
        raise argparse.ArgumentTypeError("speed must be between 0 and 100")
    return number


def _kelvin(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("kelvin must be an integer") from exc
    if not MIN_KELVIN <= number <= MAX_KELVIN:
        raise argparse.ArgumentTypeError(
            f"kelvin must be between {MIN_KELVIN} and {MAX_KELVIN}"
        )
    return number


def _color_arg(value: str) -> tuple[int, int, int]:
    try:
        return parse_color(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--subnet",
        metavar="CIDR",
        help="IPv4 LAN CIDR to scan (default: the default-route subnet; at most /22)",
    )
    parser.add_argument(
        "--timeout",
        type=_positive_timeout,
        default=DEFAULT_TIMEOUT,
        metavar="SECONDS",
        help=f"network timeout in seconds (default: {DEFAULT_TIMEOUT:g})",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit machine-readable JSON",
    )


def _add_target(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--host",
        action="append",
        metavar="IP|OCTET",
        help=(
            "bulb IPv4 address or last octet (e.g. 39 for 192.168.x.39); repeat or "
            "comma-separate. Omit to discover every bulb on the LAN."
        ),
    )


def _add_wait(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--wait",
        nargs="?",
        const=WAIT_SETTLE_SECONDS,
        default=0.0,
        type=_wait_seconds,
        metavar="SECONDS",
        help=(
            f"after sending, wait SECONDS (default {WAIT_SETTLE_SECONDS:g} when no value is "
            "given), then query the bulb to confirm; default: do not wait"
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    examples = """\
examples:
  ./briturn.py discover                 # find bulbs (prints IP, MAC, state)
  ./briturn.py status                   # query and print both bulbs
  ./briturn.py on --host 39             # turn on the bulb at 192.168.x.39
  ./briturn.py off                      # turn off every bulb found
  ./briturn.py color 'red' --brightness 60
  ./briturn.py color '#ff8800' --host 40
  ./briturn.py white --kelvin 3000 --brightness 40
  ./briturn.py brightness 30            # dim keep colour/temperature
  ./briturn.py effect colorloop --speed 80 --host 39
  ./briturn.py toggle --host 40 --wait
  ./briturn.py status --json

Quote hex colours in a shell: 'color #ff8800' would treat '#ff8800' as a comment.
"""
    parser = argparse.ArgumentParser(
        prog="briturn.py",
        description=(
            "Control Briturn/Surplife (JM Zengge) Wi-Fi bulbs directly over the LAN "
            "using the Zengge 2014 protocol on TCP 5577."
        ),
        epilog=examples,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("discover", help="scan the LAN for bulbs and print their state")
    _add_common(p)
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("status", help="query bulbs and print their state")
    _add_common(p)
    _add_target(p)
    p.set_defaults(func=cmd_status)

    for name, help_text in (
        ("on", "turn bulbs on"),
        ("off", "turn bulbs off"),
        ("toggle", "toggle bulbs (queries current state first)"),
    ):
        p = sub.add_parser(name, help=help_text)
        _add_common(p)
        _add_target(p)
        _add_wait(p)
        p.set_defaults(func=cmd_write)

    p = sub.add_parser("color", help="set an RGB colour (optionally with brightness)")
    _add_common(p)
    _add_target(p)
    _add_wait(p)
    p.add_argument(
        "color",
        type=_color_arg,
        metavar="COLOR",
        help="RGB colour: #RRGGBB, RRGGBB, '#RGB', 'r,g,b', or a name (red, green, blue, ...)",
    )
    p.add_argument(
        "--brightness",
        type=_percent,
        default=100,
        metavar="PERCENT",
        help="brightness 1-100 (default: 100)",
    )
    p.set_defaults(func=cmd_write)

    p = sub.add_parser("white", help="set a white colour temperature (optionally with brightness)")
    _add_common(p)
    _add_target(p)
    _add_wait(p)
    p.add_argument(
        "--kelvin",
        type=_kelvin,
        default=DEFAULT_WHITE_KELVIN,
        metavar="K",
        help=f"colour temperature {MIN_KELVIN}-{MAX_KELVIN} K (default: {DEFAULT_WHITE_KELVIN})",
    )
    p.add_argument(
        "--brightness",
        type=_percent,
        default=100,
        metavar="PERCENT",
        help="brightness 1-100 (default: 100)",
    )
    p.set_defaults(func=cmd_write)

    p = sub.add_parser(
        "effect",
        help="start a built-in lighting effect (stop with 'color' or 'white')",
    )
    _add_common(p)
    _add_target(p)
    _add_wait(p)
    p.add_argument(
        "name",
        choices=list(EFFECTS),
        metavar="EFFECT",
        help="one of: " + ", ".join(EFFECTS),
    )
    p.add_argument(
        "--speed",
        type=_speed_percent,
        default=80,
        metavar="PERCENT",
        help="effect speed 0-100, higher = faster (0 = slowest; default: 80)",
    )
    p.set_defaults(func=cmd_write)

    p = sub.add_parser(
        "brightness", help="change brightness while keeping the current colour or temperature"
    )
    _add_common(p)
    _add_target(p)
    _add_wait(p)
    p.add_argument(
        "level",
        type=_percent,
        metavar="PERCENT",
        help="brightness 1-100",
    )
    p.set_defaults(func=cmd_write)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except BriturnError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
