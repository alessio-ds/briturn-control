# Briturn / Surplife bulb control from a PC

Yes — the two bulbs at `192.168.1.39` and `192.168.1.40` can be controlled from
this PC over Wi-Fi. They speak the **Zengge 2014** binary protocol on TCP port
5577, with no account, cloud, or iPhone app needed. `briturn.py` is a
zero-dependency command-line tool and Python library for doing that.
`webapp.py` serves a local web UI with the same controls.

Tested live on the two bulbs in question: model byte `0x35` (RGB + warm white +
cool white), OUI `08:65:f0`, on a Fedora 44 / Python 3.14 machine. The same
frame set is used by the Home Assistant integrations listed under
[Sources](#sources).

## Requirements

- A Linux machine on the same LAN/IP subnet as the bulbs, with a route to
  them. This tool uses only the Python standard library (Python 3.9+, tested
  on 3.14.11) plus the `ip` utility (`iproute2`) for auto-discovery and MAC
  lookup. On a system without `ip` (e.g. stock macOS), explicit `--host` and
  `--subnet` still work; automatic discovery and MAC display do not.
- The bulbs already provisioned on Wi-Fi (they are; the Briturn app is only
  needed for initial Wi-Fi setup).
- Outbound TCP 5577 allowed from the PC. The bulbs answer on the same port.
  No inbound firewall rule is needed.
- An IPv4 connection. The bulbs are 2.4 GHz-only; a PC on the 5 GHz SSID works
  as long as both networks share the same subnet (verified here).

## Quick start

```bash
cd /home/alessiosca/Documents/briturn-mod

./briturn.py discover              # find bulbs, print IP/MAC/state
./briturn.py status                # query every bulb on the default-route subnet
./briturn.py status --json         # machine-readable
./briturn.py on --host 39          # 39 means <default-route-subnet>.39
./briturn.py off --host 39,40
./briturn.py color 'red' --host 39 --brightness 60
./briturn.py color '#ff8800' --host 40
./briturn.py white --kelvin 3000 --brightness 40 --host 39
./briturn.py brightness 30 --host 39
./briturn.py effect colorloop --speed 80 --host 39
./briturn.py toggle --host 40 --wait
./briturn.py status --host 192.168.1.39,192.168.1.40
```

`--host` accepts an explicit IPv4 address, a last octet relative to the
default-route subnet (`39` for this network), or a comma-separated/repeated
list. Omit it to discover all bulbs on the LAN. Quote hex colours in a shell
(`'#ff8800'`), otherwise `#` starts a comment.

`--wait` is optional on write commands. With no value it waits the default
2 seconds and then queries each target to report the state it read back:

```bash
./briturn.py white --kelvin 4000 --brightness 60 --host 39 --wait
./briturn.py on --host 39 --wait 2
```

`--wait` reports the state **read back from the bulb**, not a guarantee that it
equals the request: the firmware quantises/calibrates channel values (see
[Measured quirks](#measured-quirks)). Use the readback as ground truth.

Other options:

- `--timeout SECONDS` — network timeout, default 3 s, max 30.
- `--subnet CIDR` — subnet for discovery, default the default-route subnet,
  max `/22`.
- `--json` — for scripts. Query commands return `{"bulbs": [...]}`; failures
  appear under `"errors": [{"host": ..., "error": ...}]` (with `bulbs` empty
  when discovery failed). Write commands return `{"action": ..., "ok": ...,
  "results": [...]}`; per-host failures are items with `"ok": false` and an
  `"error"`. Exit status is 0 on success, 1 on a network/parse/invalid-address
  error, 2 on argument-parser errors (unknown flags/commands, out-of-range
  values).
- Example JSON status:

```json
{
  "bulbs": [
    {
      "host": "192.168.1.39",
      "mac": "08:65:f0:37:e3:bd",
      "model": "0x35",
      "power": "on",
      "is_on": true,
      "mode": "white",
      "brightness": 255,
      "brightness_percent": 100,
      "kelvin": 6411,
      "ww": 6,
      "cw": 249,
      "mode_bytes": "61 30 64",
      "raw": "81 35 23 61 30 64 00 00 00 06 0a f9 0f e6"
    }
  ],
  "errors": []
}
```

State is also available from Python:

```python
import briturn

bulb = briturn.query_bulb("192.168.1.39")
print(bulb.state.is_on, bulb.state.mode, bulb.state.rgb, bulb.state.kelvin)
briturn.set_rgb("192.168.1.39", 255, 128, 0)
briturn.set_cct("192.168.1.39", 120, 40)   # WW/CW bytes, not Kelvin
briturn.set_effect("192.168.1.39", briturn.EFFECTS["colorloop"], speed=80)
```

## Web app

A small local web UI is included (`webapp.py` + `web/`). It uses the same
`briturn.py` library, has no third-party dependencies, and exposes the same
controls as the CLI: discover/status, on/off/toggle, RGB colour, white/CCT,
brightness, and the 20 built-in effects (with speed and stop).

```bash
./webapp.py                        # http://<this-pc>:8080/
./webapp.py --bind 127.0.0.1       # local only
./webapp.py --port 9000 --subnet 192.168.1.0/24
```

When bound to `0.0.0.0` (the default) it also prints a phone/LAN URL. There is
no login, and the bulb protocol itself is unauthenticated, so keep it on a
trusted LAN and do not port-forward it to the internet.

The backend API is local-only JSON over HTTP (`/api/meta`, `/api/status`,
`/api/discover`, `POST /api/action`) and is covered by `tests/test_webapp.py`.

## How control works

These bulbs run a small firmware state machine with two transports into it:

- **LAN:** unauthenticated, unencrypted binary frames on TCP 5577. This is what
  `briturn.py` uses.
- **Vendor app/cloud:** the Briturn app uses the same LAN frames when the phone
  is on the same network, and relays through the vendor cloud when the phone is
  remote. Both end at the same bulb state.

There is no separate cloud permission or OAuth required for local control. The
bulbs may keep a cloud connection configured; that does not block the PC.
Last write wins: if the app (or a cloud automation) and this tool send commands,
the most recent command that reaches the bulb determines the state. There is no
arbitration, no push notification, and no write acknowledgement.

### Writes are not acknowledged

`71` power, `31` colour/white and `61` effect frames are fire-and-forget; the
bulb does not reply. Only `81 8a 8b 96` returns the 14-byte state. The firmware
takes roughly 1.5–2 seconds to apply and report a new state. Querying too early
returns a stale or intermediate state.

`briturn.py` retries a failed connection once and re-queries after `--wait`; if
you write your own client, read the state again rather than assuming a frame
worked. A write that timed out may still have landed.

## Protocol reference

All frames end in a checksum: `sum(frame_bytes) & 0xff` as one appended byte.
The fixed 4-byte query is its three body bytes `81 8a 8b` plus checksum `96`.
The bulb expects exactly these byte lengths.

| Action | Frame |
|---|---|
| Query state | `81 8a 8b 96` |
| Power on | `71 23 f0 84` |
| Power off | `71 24 f0 85` |
| RGB | `31 R G B 00 00 f0 0f <sum>` |
| White (WW/CW) | `31 00 00 00 ww cw 0f 0f <sum>` |
| Effect | `61 <id> <delay> 0f <sum>` |

Examples: RGB `(255,80,0)` is `31 ff 50 00 00 00 f0 0f 7f`; CCT `(3,252)` is
`31 00 00 00 03 fc 0f 0f 4e`; colorloop at speed 80 is `61 25 07 0f 9c`.

The 14-byte state reply has this layout (indices are 0-based):

| Bytes | Meaning |
|---|---|
| 0 | `0x81` |
| 1 | model, `0x35` on these bulbs |
| 2 | power: `0x23` on, `0x24` off |
| 3 | mode/effect ID: `0x61` static colour/white; `0x25`–`0x38` a running effect |
| 4 | colour-order/wiring byte (`0x30` here), not a mode |
| 5 | stored effect speed; not brightness or CCT |
| 6–8 | R, G, B |
| 9 | warm-white level, 0–255 |
| 10 | LED firmware version (`0x0a` here), not brightness |
| 11 | cool-white level, 0–255 |
| 12 | colour mode: `0xf0` RGB, `0x0f` white |
| 13 | checksum |

Brightness is derived, not a separate wire field: RGB brightness is
`max(r, g, b)`; white brightness is `min(255, ww + cw)`. CCT is a **nominal**
linear mapping of the WW/CW bytes, `2700 + 3800 * cw / (ww + cw)` Kelvin for
`ww + cw > 0` (2700–6500 K). It is not a calibrated colour measurement.
Brightness 0 is not an off command; use the power frames. Setting a colour or
white level may also power the bulb on (the firmware does this here), so the
tool sends an explicit power-on frame after colour/white writes.

The parser validates length, header, checksum, power byte, and mode flag.
Model byte is reported; the frame layout and effects here are for the
`0x35`/SIMPLE family. Treat another model as unverified until checked.

## Measured quirks

These were measured on the actual bulbs; they explain most apparent
"wrong value" reports.

- **Firmware calibration/quantisation.** Requests are remapped by the LED
  calibration table. After 1–7 seconds waiting (so this is not a fade):
  RGB `(12,34,56)` read back `(11,32,53)`; `(10,10,10)` → `(7,7,7)`;
  `(100,100,100)` → `(99,99,99)`; `(200,100,50)` → `(198,99,49)`;
  white `(3,252)` → `(6,249)`; `(6,249)` → `(8,247)`; `(120,40)` → `(119,39)`.
  Some saturated values pass exactly: `(255,80,0)`, `(0,40,255)`,
  `(255,255,255)`, `(255,0)`, `(0,255)`.
- **Settling takes ~1.5–2 s.** A read immediately after a write can be stale
  or intermediate. Use `--wait` (2 s by default); don't poll in a tight loop
  and treat the first read as final. The tool's live test allows a tolerance
  of 4 per channel on restore and uses a saturated RGB target for an exact
  check.
- **Mixed CCT endpoints move.** The bulb's WW/CW bytes are not a pure request
  echo, especially near the cool end. The tool computes `kelvin` from the
  bytes it actually reads.
- **Writes are not acknowledged.** See above. On a timeout, re-query before
  retrying. The tool's write helpers retry a failed connection once because
  set/on/off frames are idempotent; this hides a transient refusal but not a
  cloud/app race.
- **App/cloud interference.** If someone changes the bulb in the app, the next
  query (after ~2 s) shows the new state; the app may show a stale state until
  refreshed. Close or idle the app while automating for predictable results.
- **The app's "Remote control" toggle** (in its network diagnostics) concerns
  Bluetooth remote controls/panels, not Wi-Fi/cloud permission.

### Effects

`effect` sends a built-in effect frame; the bulb starts cycling and its state
reports `effect=<name>(0x<id>)` with mode `rgb` and flag `0xf0`. The effect frame
itself powers the bulb on.

| ID | Name | ID | Name |
|---|---|---|---|
| `0x25` | colorloop | `0x2f` | green_blue_cross_fade |
| `0x26` | red_fade | `0x30` | colorstrobe |
| `0x27` | green_fade | `0x31` | red_strobe |
| `0x28` | blue_fade | `0x32` | green_strobe |
| `0x29` | yellow_fade | `0x33` | blue_strobe |
| `0x2a` | cyan_fade | `0x34` | yellow_strobe |
| `0x2b` | purple_fade | `0x35` | cyan_strobe |
| `0x2c` | white_fade | `0x36` | purple_strobe |
| `0x2d` | red_green_cross_fade | `0x37` | white_strobe |
| `0x2e` | red_blue_cross_fade | `0x38` | colorjump |

Delays are 1–31 (`1` fastest); the CLI maps `--speed 0–100` to a delay
(high speed = small delay, `0` = slowest/31, `100` = fastest/1). Verified live: `colorloop` (`0x25`) and `colorjump`
(`0x38`), including start and stop; the other IDs come from the same family
and are best-effort until exercised.

Stop an effect with a normal colour or white command, then confirm with
`status`/`--wait`:

```bash
./briturn.py effect colorloop --speed 80 --host 39 --wait
./briturn.py white --kelvin 4000 --brightness 80 --host 39 --wait
./briturn.py status --host 39
```

Power-off and power-on frames do **not** stop an effect: while off, the state
still reports the effect, and turning the bulb back on resumes it. Only a
colour/white frame returns to static light. On one run the first white frame
sent immediately after an effect that had auto-powered an off bulb was
ignored; the next one stopped it. If the readback still shows an effect,
resend the stop and check `mode_bytes`/`effect` again. Byte 5 varies with the
effect/speed and is not a stable speed readout. Effect frames carry no
brightness byte; effects run at full brightness, and a `brightness` command
stops the effect because it sends an RGB/CCT frame. If you stop an effect with
`brightness`, the effect's last frame can still leave the bulb at 100%; send
`brightness` again for the level you want.

## Concurrent use and app/cloud behaviour

- Six simultaneous state queries were tested and all succeeded (0.04–1.1 s);
  three simultaneous RGB writes all applied. A second query succeeded while a
  socket was held open. A held socket can receive an extra duplicate 14-byte
  state reply; `briturn.py` opens a fresh connection per frame and closes it.
- The Home Assistant integrations deliberately serialise per bulb and cap
  concurrency. `briturn.py` is conservative: commands run one at a time within
  a write operation, discovery uses a bounded worker pool. That is within the
  tested envelope.
- Avoid keeping long-lived connections open; APs on this family may rate-limit
  new connections.
- Use of the app alongside the PC is safe, but last writer wins and there is
  no push. Automated runs should close or idle the app; otherwise re-query
  after changing anything in the app.

## Bluetooth fallback (optional)

The same bulbs expose Bluetooth LE and are reachable from this PC's adapter
without the app or cloud. Bluetooth is **not wired into `briturn.py`** because
Wi-Fi already works with zero dependencies; it is a fallback if TCP is blocked
(e.g. client isolation/VLAN) or for diagnostics.

Observed with BlueZ and a manual `bleak` probe (no pairing needed):

- Advertised names/MACs: `IOTWF52E` (`08:65:f0:37:e5:30`) and `IOTWF3BC`
  (`08:65:f0:37:e3:be`); OUI `08:65:f0` (JM Zengge). Service-data UUID range
  `0x5a01` is present.
- GATT: service `0000ffff-...`, write characteristic `0000ff01-...`, notify
  characteristic `0000ff02-...` (also `0000fe00-...` with `ff11`/`ff22`).
- The same Zengge state layout is used. A **plain** `81 8a 8b 96` write to
  `ff01` produced no notification on this firmware. The working query was
  transport-wrapped: write `00 01 80 00 00 04 05 0a 81 8a 8b 96`; the notify
  value had an 8-byte transport header followed by a JSON payload whose `data`
  hex decoded to the 14-byte `81 35 ...` state (verified on `IOTWF3BC`; both
  bulbs were connected).
- BLE requires `bleak` (`pip install --user bleak`); BLE **writes** were not
  exercised. Connect on demand, read, and disconnect: while a BLE client holds
  the link, the vendor app may not be able to connect.

Bluetooth provisioning/status is therefore a real app-free fallback, but the
Wi-Fi/TCP path is the supported, tested route.

## Tests

```bash
# Unit + fake-bulb integration tests; live test is skipped by default
python3 -m unittest discover -s tests -p 'test_*.py'
# -> 95 tests, 1 skipped, ~2.6 s

# Full suite including the real bulbs. This changes colours and then restores
# the original state; both bulbs must be reachable.
BRITURN_LIVE=1 python3 -m unittest discover -s tests -v
# -> 95 tests, ~26 s, OK (on 2026-12-18)
```

The suite covers frame builders/checksums, state parsing and formatting,
CCT/RGB maths, the CLI parser, retries/malformed replies, discovery, a
simulated bulb, and a live round-trip test that restores the original state.
`tests/test_verify.py` adds an independent verifier's regression checks
(checksums, parsing bounds, host expansion, JSON/exit codes, brightness edge
cases). `tests/fake_bulb.py` is an in-process TCP simulator for offline testing.
An independent verification report is in `VERIFY.md`.

## Limitations and troubleshooting

- **Bulb not found or times out:** check that the PC and bulbs are on the same
  subnet/VLAN (guest networks and client isolation block TCP 5577), that the
  bulb is powered, and that its DHCP address has not changed. Run `discover`
  with the correct `--subnet`. Ping/ARP success is not enough if TCP 5577 is
  filtered.
- **A bulb's IP changed:** use `discover` or an explicit `--host IP`. The
  `--host 39` shorthand always resolves against the default-route subnet, not
  the bulb's previous address; it assumes a `/24`. With a larger `--subnet`
  (e.g. `/23`) pass the full IP instead.
- **Write appears to do nothing:** wait ~2 s and query; check the app/cloud
  isn't racing you. A timeout may still have applied; re-query before retrying.
- **`color '#000000'` is not a reliable "off":** the firmware may ignore a
  black RGB frame in RGB mode, or leave white mode at 0/0 brightness. Use
  `off` to turn the bulb off.
- **State looks stale in the app after PC control:** the app has no push on
  this transport; refresh/reopen it. Local queries are the ground truth.
- **Effect won't stop:** resend a colour/white frame and verify with `status`.
  Power-on/off frames do not clear it.
- **Other models/variants:** the parser reports the model byte; the plain
  `31`/`71`/`81` commands and effect IDs here are verified for `0x35` with LED
  version `0x0a` (firmware family `WF.4C.35.286.0`, V10_ZG-BK38-BP101 on the
  reference units). Newer/variant firmware may use a 23- or 25-byte protocol;
  the tool still sends plain frames, which this model accepts.
- **Security:** TCP 5577 is unauthenticated and unencrypted. Anyone on the same
  LAN can control the bulbs. Do not port-forward 5577 to the internet.
- **No scenes/music sync here:** this tool exposes power, RGB, white/CCT,
  brightness and the 20 hardware effects. Scenes are app-level; BLE scene
  commands belong to other Zengge models.

## Sources

Protocol and interoperability references used:

- [vikstrous/zengge-lightcontrol](https://github.com/vikstrous/zengge-lightcontrol)
- [Danielhiversen/flux_led](https://github.com/Danielhiversen/flux_led) —
  effect IDs/frames and 0x35 quirks (`models_db.py`, `protocol.py`,
  `base_device.py`, `pattern.py`); issue #398 on Surplife app state sync.
- [jamesrom/ha-briturn](https://github.com/jamesrom/ha-briturn)
- [mufl1/ha-briturn-lights](https://github.com/mufl1/ha-briturn-lights) —
  plain frame set, CCT maths, parser semantics, concurrency limits.
- [MichaelBruck/briturn-google-home](https://github.com/MichaelBruck/briturn-google-home)
  — diagnostics/FINDINGS.md for model 0x35, firmware family and cloud-vs-local
  behaviour.
- [8none1/lednetwf_ble](https://github.com/8none1/lednetwf_ble) — BLE GATT
  transport, transport wrapper, manufacturer data and SIMPLE-protocol notes.
- [kirillsimin/zengge-lightbulbs](https://github.com/kirillsimin/zengge-lightbulbs),
  [ArthurPierce23/surplife-ble](https://github.com/ArthurPierce23/surplife-ble),
  [NathanBland/ha-surplife-ble](https://github.com/NathanBland/ha-surplife-ble)
  — same-family context.
- Local working copies and detailed notes: `research.md`. The original product
  listing is <https://s.lazada.co.th/s.0QZW9U>.
