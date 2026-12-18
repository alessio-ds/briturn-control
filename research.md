# Research notes: Briturn / Zengge model 0x35 — local control, effects, BLE, and app/cloud interactions

Researcher report for task-2. Scope: the two bulbs on 192.168.1.39 and 192.168.1.40
(model byte `0x35`, OUI `08:65:F0`, Zengge 2014 query on TCP 5577). The researcher's
live bulb access was read-only (`81 8A 8B 96` only); the lead's later live tests
(writes, BLE, effects, concurrency, calibration) are in the addendum at the end and
in `README.md`. Clones inspected: `ha-briturn`,
`ha-briturn-lights`, `zengge-lightcontrol`, `flux_led` (now
`lightinglibs/flux_led`), `briturn-google-home` (MichaelBruck), `lednetwf_ble`
(8none1), `zengge-lightbulbs`, `briturnplug`, `surplife-ble`, `ha-surplife-ble`.
Paths below are the actual clones under `/tmp/research-repos/` or
`/tmp/ha-briturn*`.

## 0. Live observations and a coverage caveat

Read-only queries captured earlier in this session (each was answered by a fresh
TCP connection, 14-byte reply, checksum valid):

| Bulb | Reply | Decode |
|---|---|---|
| 192.168.1.39 | `81 35 23 61 30 38 00 00 00 06 0a f9 0f ba` | on, static white, RGB 0/0/0, WW=6, CW=249, ver 0x0A, mode flag 0x0F |
| 192.168.1.40 | `81 35 23 61 30 50 00 00 00 06 0a f9 0f d2` | on, static white, RGB 0/0/0, WW=6, CW=249, ver 0x0A, mode flag 0x0F |

Both bulbs stopped responding at **21:13:35**: ARP FAILED/INCOMPLETE, ping 100 %
loss, TCP 5577 timeouts, no host answering on 5577 in a full 192.168.1.0/24 scan,
and a fresh BLE scan saw no `IOTWF` devices. The lead independently confirmed the
same and did not power-cycle anything. The user had switched the bulbs off at the
wall; they were powered back on at **22:13** and both returned ON, white 6/249
(6411 K), full brightness. The TCP concurrency probe, the BLE query over `ff01`,
and the effect/CCT re-tests that were pending in the original report were then
performed; see the addendum at the end. The calibration subsection in §4 was
corrected there too.

## 1. App/cloud control vs local TCP 5577

**How they relate.** They are alternative transports into one firmware state
machine, not separate control planes with separate state. TCP 5577 is
unauthenticated, unencrypted binary and is the same command set the vendor app
uses on the LAN (`zengge-lightcontrol/README.md`: the app talks to the bulb and to
the cloud server; "Remote control works over HTTP protocol transfer"; "Commands
sent that way can control only the bulb, not the router"; TCP 5577 has no
auth/crypto). The app uses local LAN when the phone is on the same network and
the cloud relay when remote; either way the command ends at the same bulb state.
The cloud endpoint does **not** gate local control: MichaelBruck's units "still
report their existing cloud endpoint configured; it was queried but not disabled
or changed. Local query success does not depend on OAuth"
(`briturn-google-home/diagnostics/FINDINGS.md:158-159`), and their project exists
because the vendor cloud link to Google Home was broken while local control kept
working (`README.md:18-25`). Both HA integrations state the same:
`ha-briturn-lights/README.md:20` ("Send commands directly over the local network;
no cloud account is used by this integration"), `docs/troubleshooting.md` ("The
integration controls bulbs on the LAN and does not connect through the vendor
cloud"), and `ha-briturn/README.md` (LAN-only, credits all three protocol
projects). The only app dependency is initial Wi-Fi provisioning ("Confirm that
every bulb has already been paired with Wi-Fi in the Briturn or Surplife app",
`docs/troubleshooting.md`); both bulbs are already on Wi-Fi.

**Conflict / state sync.** There is no arbitration and no ownership: the last
write to the bulb's state wins, whether it came from the app, the cloud relay, or
the PC. There is also **no acknowledged write** on the local path (see §4), so
the sender cannot tell "applied" from "dropped" except by re-querying. Relevant
evidence:

- No push/ack on the local write path: both HA integrations send `31`/`71`
  frames and read nothing; only the `81` query returns state
  (`ha-briturn-lights/custom_components/briturn/protocol.py:65-84, 99-129`).
  `zengge-lightcontrol/control/protocol.go` likewise only parses a state reply.
- Cross-control desync is real on this family: `flux_led` issue #398 (0x35,
  AK001-ZJ21411, firmware 11.94): "When same is tried in Surplife app - it works,
  but in HomeAssistant changes are not reflected in card." That is the 23-byte
  firmware where push updates are missing; on our v10 hardware state must be
  polled, so an external app/cloud change shows up only on the next query.
- A read-back taken too early returns an intermediate state: `ha-briturn-lights`
  CHANGELOG 0.1.2 "Keep freshly commanded state briefly to prevent Home
  Assistant's immediate post-command poll from reverting it to stale device
  data" (`CHANGELOG.md:29-31`); `flux_led` explicitly ignores channel state while
  a fade is in progress (`flux_led/base_device.py:813-842`: "devices 'FADE' into
  the state requested") and sets transition windows in `_set_transition_complete_time`
  (`base_device.py:1191-1233`).
- A failed write may still have landed: "If read-back fails, a write may already
  have reached the bulb; check status before retrying"
  (`briturn-google-home/README.md:136-137`).

**Recommendation.** It is safe to use both the app and local control; closing
the app is **not required**. For deterministic automation: close or idle the
Briturn app (and any cloud automation) while the PC is sending commands, or at
least avoid sending from both at once; treat every state as last-writer-wins;
after any external change re-query (wait ~2 s) instead of trusting the app's
display or an immediate read-back. If the phone is off-LAN (cloud/remote mode),
its commands travel through the vendor cloud with extra latency and can race
with local writes; local query is the ground truth. The app's "Remote control"
toggle in network diagnostics concerns Bluetooth remote controls/panels, not a
Wi-Fi/cloud permission (`FINDINGS.md:139-141`).

**Can the iOS app's "WiFi" control be used from the PC?** Yes. The app's Wi-Fi
path is the same LAN path; nothing on TCP 5577 needs an account, token, or OAuth.
The things that can stop PC control are network topology (different
subnet/VLAN, guest Wi-Fi/client isolation, AP rate-limiting new connections —
`docs/troubleshooting.md`), a changed DHCP address, or the bulb being powered
off; not cloud auth. The bulbs keep talking to their cloud endpoint in parallel,
which is harmless for local commands but is another possible writer.

## 2. Hardware effects and the meaning of query bytes [3..5]

**What `61 30 38` / `61 30 50` mean.** In the 14-byte state layout
(`81 model power preset mode speed R G B WW version CW colourtype csum`):

- **[3] = 0x61** — static colour/white mode. On SIMPLE 0x35-class devices
  byte 3 is the mode/effect ID: `0x61` means idle static, and a running effect
  would show `0x25`–`0x38` there (`lednetwf_ble/protocol_docs/08_state_query_response_parsing.md:51-58`).
  `zengge-lightcontrol` calls 0x61 `ModeColor = 97`; `flux_led` calls it
  `preset_pattern` (0x61). Both bulbs are static; no effect is running.
- **[4] = 0x30** — **not a mode** on these bulbs. For SIMPLE devices byte 4 is
  "colour order (high nibble) and wiring type (low nibble)" (`08_...md:36, 78`);
  the docs say for RGBCW 0x35 to read white "whatever byte 4 holds" (`17` on a
  BLE v9 sample, `08_...md:121`). `flux_led`'s 0x35 model only maps modes `0x01`
  and `0x17` and otherwise falls back to `RGB_CCT` (`flux_led/models_db.py:1059`,
  `base_device.py:459-462`). 0x30 is observed on both live bulbs and on
  MichaelBruck's two reference bulbs (`FINDINGS.md:171-172`); older units
  reported 0x21. Do not parse it.
- **[5] = 0x38 (56) / 0x50 (80)** — the stored effect **speed** ("Slowness" in
  `zengge-lightcontrol`, "speed" in `flux_led`'s raw state). `flux_led` PR #438
  ("Handle speed not being in delay format for newer 0x35 devices") states: "For
  the 25 byte protocol speed is the actual speed not in delay format", and adds
  `speed_is_delay = False` for `ProtocolLEDENET25Byte`
  (`flux_led/protocol.py:1433-1441`). This is the one byte that differs between
  the two bulbs while their visible state (RGB 0/0/0, WW 6, CW 249) is identical
  — i.e. leftover stored speed, not brightness or CCT. It does not affect
  static output.

Also: [6..8] RGB, [9] WW, [10] LED version 0x0A, [11] CW, [12] colour mode
0x0F = white, [13] checksum. **Byte 10 is version, not brightness**, and byte 5
is not brightness either; bytes 3 and 4 are not a mode/speed pair on this model.

**Are hardware effects available over TCP 5577 for 0x35?** The hardware family
supports them; the evidence is indirect for the TCP v10 path:

- `flux_led` declares model 0x35 as `Bulb RGBCW` with `ProtocolLEDENET25BYTE`
  for version >= 10 (`flux_led/models_db.py:1031-1066`). For that protocol
  `dimmable_effects` is `False`, so its non-dimmable effect list is the 20
  presets `0x25`–`0x38` (`flux_led/base_device.py:606-645`;
  `flux_led/pattern.py` `EFFECT_MAP`: 0x25 colorloop, 0x26..0x2c fades,
  0x2d..0x2f cross-fades, 0x30..0x37 strobes, 0x38 colorjump). The send path is
  `_generate_preset_pattern` → `construct_preset_pattern`
  (`base_device.py:1291-1309`), which for 25-byte is inherited from the 8-byte
  class: `61 <pattern> <speedToDelay(speed)> 0F <cksum>`
  (`flux_led/protocol.py:1056-1062`), with UI speed 0–100 mapped to the
  inverted 1–31 byte (`speedToDelay`, `flux_led/utils.py:106-114`).
- The BLE protocol docs for the same product family say SIMPLE devices accept
  `61 <id> <speed> 0F cks` (effect IDs 37–56 = 0x25–0x38), with speed 1–31
  inverted; for product 0x35 at LED version 10 they instead select
  `E0 02 00 <id> <speed> <brightness>` (speed percent 0–100)
  (`lednetwf_ble/protocol_docs/06_effect_commands.md`). The 25-byte TCP PR #438
  speed finding above is consistent with a 0–100 speed store on v10.
- None of the three Briturn tools actually verifies effects live:
  `ha-briturn` and `ha-briturn-lights` expose only power/RGB/CCT/brightness;
  MichaelBruck's controller "refuses effects or ambiguous zero-channel states"
  (`README.md:126-128`). The researcher could not send any effect frame
  (queries only); the lead did verify `61` frames live at 22:35 — see the
  addendum.

**Recommendation at research time (live tests in the addendum confirmed the
frame; speed scale remains partly unpinned).** Effects are clearly present in
the model's feature set, but the exact v10 TCP effect frame/speed scale was not
pinned down by the researcher and was not exercised on these bulbs then. Safest
options:

1. For v1, don't expose effects; document that 20 presets `0x25`–`0x38` exist
   and that `flux_led` drives them with `61 <id> <delay> 0F <cksum>` on 0x35.
2. If you want one optional command, expose a small allowlist (`colorloop`,
   `red_fade`, `green_fade`, `blue_fade`, `colorjump`, etc.) that sends exactly
   flux_led's frame `61 <id> <speedToDelay(speed)> 0F <cksum>` (e.g. colorloop
   at UI speed 80 → `61 25 07 0F <cksum>`), waits 2 s, and checks that read-back
   byte [3] equals `<id>`. Stop with any RGB/CCT frame (restores [3]=0x61) or a
   power cycle. If [3] does not change, the fallback candidate is the v10
   `E0 02 00 <id> <speed percent> <brightness>` payload (possibly inside the
   `B0 B1 B2 B3` wrapper that flux_led's 25-byte colour/white writes use).
3. Do not promise scenes: `E1 01` scene commands belong to other products
   (0x3D etc.); nothing in the 0x35 sources documents scenes. Speed semantics
   are the only unknown; the effect IDs are consistent across sources.
4. The 0x61 frame has no brightness byte, so effect brightness is not
   controllable through it (0x38/E0 02 carry brightness). Never send brightness
   0 to an effect command — it turns many bulbs off (`06_effect_commands.md`).

## 3. BLE fallback

**Feasibility: yes, the bulbs are reachable over BLE from this PC, with no app
or cloud.** Observed on the PC's adapter (`hci0`, BlueZ 5.88, powered):

- Active scan found `08:65:F0:37:E5:30` **IOTWF52E** (RSSI about -58 dBm) and
  `08:65:F0:37:E3:BE` **IOTWF3BC** (RSSI about -70 dBm), OUI JM Zengge
  `08:65:F0`. (No pairing was needed for GATT inspection.)
- Read-only GATT inspection of IOTWF52E (connected, read services, disconnected;
  no writes, no state changed) exposed: `00001800` (GAP: 2a00 name, 2a01
  appearance), `00001801` (GATT: 2a05, 2b29, 2b2a, 2b3a), **`0000ffff-0000-1000-8000-00805f9b34fb`**
  with characteristics **`0000ff01-...` (write)** and **`0000ff02-...`
  (notify + CCCD `00002902-...`)**, and `0000fe00-...` (ff11, ff22). The UUID
  list also included `00005a01-0000-1000-8000-00805f9b34fb`; 0x5Axx is Zengge's
  service-data UUID range (`lednetwf_ble/protocol_docs/02_manufacturer_data.md:37-40`),
  but I did not capture the raw advert/service-data payload before the bulbs
  went offline.
- This is exactly the `lednetwf_ble` GATT layout (`protocol_docs/09_python_guide.md:11-13`:
  `SERVICE_UUID=0000ffff`, `WRITE_UUID=0000ff01`, `NOTIFY_UUID=0000ff02`) and
  the same `81` state layout as Wi-Fi (WW byte 9, CW byte 11, RGBCW 0x35 rules;
  `08_state_query_response_parsing.md:121`), so BLE is the **same Zengge
  protocol over a different transport**: write `81 8A 8B 96` to `ff01`, state
  comes back on `ff02`/adverts; RGB/white/power use the same `71`/`31` command
  layouts. BLE is unauthenticated and does not use the cloud. (Live update:
  the plain `81 8A 8B 96` write got no notification on this v10 firmware; the
  transport-wrapped query worked and is documented in the addendum.)
- `bleak` was not installed system-wide; `pip install --user bleak` succeeded
  and imports. The researcher's first query attempt while the bulbs were
  offline found nothing; a later live probe at 22:29 succeeded (see addendum).
  The GATT inspection above was done while they were online.
- BLE state is also broadcast in manufacturer-data adverts (WW at manufacturer
  byte 21, CW at 23 for RGBCW 0x35, `08_...md:121`; the state block is described
  in `02_manufacturer_data.md`), so passive status reads are possible without a
  connection.

**Worth adding?** Feasible, but **not needed for the core deliverable**. TCP 5577
already works and needs zero dependencies; BLE would add `bleak` (or an
`asyncio`/D-Bus or `bluetoothctl` subprocess shim) and a second transport to
maintain. It is a genuinely useful fallback if the PC cannot reach the bulbs over
TCP (client isolation, VLAN, AP rate-limiting), for diagnostics, or for
provisioning/state when Wi-Fi is down. If added: connect on demand, subscribe to
`ff02`, write `81 8A 8B 96`, parse the same 14-byte state; write the same
`71`/`31` frames; disconnect after each action rather than holding the link —
while a BLE client holds the connection the vendor app cannot connect
(`lednetwf_ble/README.md`). Also note the vendor app (per `lednetwf_ble` issue
#184) is a rebranded Zengge app and the bulbs are Wi-Fi+Bluetooth, so BLE
control needs nothing from the app.

## 4. Protocol/model quirks (0x35)

**Feature set.** RGBCW: RGB channels plus warm-white and cool-white channels
(`ha-briturn/README.md` frame table: `31 R G B 00 00 F0 0F` for RGB,
`31 00 00 00 WW CW 0F 0F` for white; `ha-briturn-lights/README.md:25` "model byte
0x35, RGB + warm white + cool white"; `flux_led/models_db.py:1050` "Bulb RGBCW",
`color_modes=COLOR_MODES_RGB_CCT`, `channel_map={}` = R,G,B,W,W order;
MichaelBruck: "RGB+CCT", model 0x35 (RGBCW), firmware family `WF.4C.35.286.0,
V10_ZG-BK38-BP101`). CCT is a **nominal** 2700–6500 K linear WW/CW mapping, not
a measured calibration (`ha-briturn-lights/custom_components/briturn/color.py:4-26`;
`briturn-google-home/README.md:130`). Live verification by MichaelBruck:
WW/CW 233/11 → 2871 K, 84/43 → 3987 K, 169/86 → 3982 K, 252/0 → 2700 K
(`FINDINGS.md:157-172`), which matches the linear formula
`K = 2700 + 3800 * CW / (WW + CW)`. Our bulbs' live 6/249 gives a nominal
2700 + 3800*249/255 ≈ **6411 K** at white brightness min(255, 6+249) = 255.

**Brightness semantics.** White brightness = `min(255, WW+CW)`; RGB brightness =
`max(R,G,B)`; a white-mode state has RGB 0/0/0 and RGB state has WW/CW 0.
`ha-briturn-lights` encodes `ww = round(b*(1-ratio))`, `cw = b-ww` with
`ratio=(K-2700)/3800` so `ww+cw = b` and `b` is 0–255; the RGB helpers scale to
`max(r,g,b)=brightness` (`color.py`, `protocol.py:99-129`). `ha-briturn`'s older
parser uses `max(ww,cw)` for white, which is wrong for mixed CCT; use
`min(255,ww+cw)`. A zero brightness level is not an `off` command, and firmware
may power on when colour/brightness is set, so send explicit power `71 23 F0`
or `71 24 F0` (`briturn-google-home/README.md:131-132`).

**Writes are not acknowledged.** `31` and `71` frames have no reply on the path
both integrations use: `ha-briturn-lights` writes and drains, only the query
reads 14 bytes (`protocol.py:138-260`); `ha-briturn` is the same; the lead's
`briturn.py` comment says the same (`briturn.py:56-60`). `flux_led` has separate
power-state message handling, but the reference Briturn tools verify writes by a
**fresh query** after a delay. Treat a write as "sent, maybe applied"; never
retry blindly after a timeout (it may already have landed), and read state first.

**Checksums.** `sum(frame_bytes) & 0xFF` appended as the last byte; verified for
the live replies (`81 35 23 61 30 38 00 00 00 06 0a f9 0f ba` sums to 0xBA; the
0x40 reply to 0xD2) and used by all builders: `ha-briturn-lights/protocol.py:56-84`,
`flux_led/protocol.py` `construct_message`, `zengge-lightcontrol`. Query reply
validation: byte 0 = 0x81, byte 2 in {0x23,0x24}, byte 12 in {0xF0,0x0F}, byte 13
= sum(bytes 0..12)&0xFF, length 14 (`ha-briturn-lights/protocol.py:99-129`).

**Frames that work on 0x35 v10.** Plain 9-byte-style commands are what the two
HA integrations send and were tested on the same model (ha-briturn-lights:
tested with B0F13RLQRM, 0x35; e.g. `31 00 00 00 WW CW 0F 0F` + checksum,
`71 23 F0` / `71 24 F0`, query `81 8A 8B 96`). `flux_led`'s 25-byte protocol
uses `B0 B1 B2 B3`-wrapped `E0 01` HSV/temperature payloads for colour/white
(`flux_led/protocol.py:1539-1610`; `FINDINGS.md:177-183`), and its state query
is still the plain `81 8A 8B 96`; the bulbs reply with the plain 14-byte state
(not the `EA 81` extended state used by some firmware variants). Both frame
styles are accepted by this hardware family; the plain frames are simpler and
are what the lead's controller uses. No `B0` wrapper is required for
power/query/plain colour/CCT.

**Transition/settling time.** Allow ~2 s before reading back: `ha-briturn-lights`
CHANGELOG 0.1.2 (immediate post-command poll returned stale state);
`flux_led` fade guards (`base_device.py:813-842, 1191-1233`: transition time =
`STATE_CHANGE_LATENCY + speedToDelay(speed)/100`, preset-pattern latency);
lead's live tests observed "roughly 1.5–2 s to apply and report a new state"
(`briturn.py:56-60`). BLE issue #106 saw intermediate states ~0.3 s after a BLE
command; TCP appears slower. Do not poll faster than the fade window and expect
truth; a readback inside it is an intermediate state, not a contradiction.

**TCP connection behaviour/limits.** The reference integration deliberately
serializes commands per bulb, caps command concurrency at 2 and query concurrency
at 48, retries one transient command timeout (0.15 s backoff), and closes
connections with a bounded close wait (`ha-briturn-lights/protocol.py:12-35,
138-260`); CHANGELOG 0.1.5: "Limit concurrent TCP traffic to the bulbs and retry
transient command timeouts once"; README:21. Troubleshooting notes APs may
rate-limit new connections. Practical guidance: one fresh connection per frame,
close promptly, keep writes serialized (or at most 2 at once), don't hold
long-lived sockets; if a timeout occurs, re-query before retrying. The lead's
6-way-concurrent query probe, held-socket test, and 3-way RGB write test were
run live after 22:13 and all succeeded (details in the addendum); the safe
default is still the reference integration's limits.

**The `3,252` → `6,249` read-back (corrected after live tests).** The original
report mislabelled the byte pairs as Kelvin temperatures. A request with
**WW=3, CW=252** (nominal 6455 K) reads back **WW=6, CW=249** (6411 K), stable
at 1, 2.2, 4 and 7 s; a request at **3252 K** (WW=218, CW=37) reads back
WW=220, CW=35 (3222 K, within ~30 K). The firmware therefore applies a stable
LED calibration/quantisation table to its WW/CW channels; it is **not** a fade
and not a stale read, and no 6249 K state is involved. Further live mappings:
WW/CW `(6,249)` → `(8,247)`, `(120,40)` → `119,39`; `(255,0)` and `(0,255)`
read exact. RGB is similarly remapped: `(12,34,56)` → `(11,32,53)`,
`(10,10,10)` → `(7,7,7)`, `(100,100,100)` → `(99,99,99)`,
`(200,100,50)` → `(198,99,49)`, all stable over 1–7 s; `(255,80,0)`,
`(0,40,255)`, `(255,255,255)` pass exact. So the LED reports the raw WW/CW (or
RGB) bytes it holds; those bytes differ from the request due to calibration,
not a miscalculated Kelvin value. A 2 s wait is still needed for the write to
settle, but waiting does not remove the calibration offset.

**Other traps for the README.** State byte 10 is the LED version (0x0A = 10),
not brightness; byte 3/4/5 are as in §2; `is_on` must come from byte 2
(0x23 = on, 0x24 = off); RGB brightness comes from `max(r,g,b)`, and "keep the
unscaled hue" needs care because a *scaled* readback at low brightness quantises.
`ha-briturn` is the naive implementation (no checksum validation, white
brightness = max(ww,cw)); prefer `ha-briturn-lights`' parser semantics.

## 5. What the lead should put in README / final answer

1. **Local control needs no app account, cloud, or OAuth.** TCP 5577 is
   unauthenticated Zengge 2014; the app is only needed once to provision Wi-Fi.
   The bulbs keep a cloud endpoint configured and may be reachable by the app
   from anywhere, but that does not block local control. No cloud-only auth
   blocks the PC's "WiFi" path; the practical blockers are network topology
   (subnet/VLAN, client isolation, AP connection rate limiting) and DHCP IP
   changes.
2. **Safe to use the app alongside local control; last writer wins.** No
   arbitration, no write acknowledgement, no push on this transport. Close/idle
   the app during automated runs for predictability; otherwise re-query after
   ~2 s. Phone-off-LAN (cloud relay) commands add latency and can race with PC
   writes. The app's "Remote control" setting is about BT remotes, not Wi-Fi.
3. **State reading: `[3]=0x61` means static colour/white mode; `[4]` is a
   colour-order/wiring byte (not a mode); `[5]` is the stored effect speed
   (0x38=56 for .39, 0x50=80 for .40; reference units 0x50), not brightness or
   CCT.** Do not parse bytes 3–5 as mode/brightness; brightness/CCT come from
   RGB and WW/CW bytes 6–11. Byte 10 is LED version 0x0A; byte 12 is colour mode.
4. **Model 0x35 = RGBCW, nominal 2700–6500 K linear WW/CW mapping**, white
   brightness `min(255, WW+CW)`, RGB brightness `max(r,g,b)`; RGB and white are
   mutually exclusive in state (RGB 0/0/0 in white mode). Firmware may auto-power
   on when setting colour/brightness; send explicit on/off; zero brightness is
   not off.
5. **Writes are unacknowledged; verify by fresh query after ~2 s** (the 1.5–2 s
   settling, likewise the 3252 K → 6249 K readback, is a fade-in-progress /
   stale-read issue, not a CCT-mapping bug). On timeout, re-query before
   retrying; don't retry blindly.
6. **Commands/frames** (all checksum `sum & 0xFF`): query `81 8A 8B 96`;
   on/off `71 23 F0` / `71 24 F0`; RGB `31 R G B 00 00 F0 0F`; CCT
   `31 00 00 00 WW CW 0F 0F`; reply is 14 bytes `81 35 ... csum`, validate
   checksum, power byte, mode flag, length. Plain `31`/`71` frames work on 0x35
   v10 (both HA integrations, tested on the same model); flux_led's B0-wrapped
   25-byte frames also work but are not needed for power/query/plain colour/CCT.
7. **Connection behaviour:** one fresh TCP connection per frame, close promptly,
   serialize writes per bulb (ideally ≤2 concurrent commands), don't hold
   long-lived sockets; reference integration retries a transient timeout once
   and notes AP rate limits. Lead live tests: six concurrent queries all
   succeeded (0.04–1.1 s); a second query worked while a socket was held (the
   held socket got an extra duplicate 14-byte reply); three concurrent RGB
   writes all applied. Safe default remains one frame per connection.
8. **Effects:** hardware supports 20 presets 0x25–0x38; the state shows the
   effect ID in byte 3 and flag 0xf0. `flux_led` drives them for 0x35 with
   `61 <id> <speedToDelay(speed)> 0F <cksum>`. Live-verified: colorloop
   `61 25 07 0f 9c` → `[3]=0x25`; colorjump `61 38 07 0f af` → `[3]=0x38`; the
   effect frame auto-powers an off bulb; power-off/on preserves the effect.
   Stop with a `31` RGB/CCT frame; after an effect auto-powered an off bulb the
   first stop frame was ignored once, the second worked. Byte 5 is not a stable
   speed readout. Only those two effects were exercised; the other IDs are
   best-effort from the same family. Don't promise scenes.
9. **BLE fallback:** feasible and app-free (IOTWF52E `08:65:F0:37:E5:30`,
   IOTWF3BC `08:65:F0:37:E3:BE`; GATT `ffff/ff01 write/ff02 notify`); same Zengge
   protocol. A live status query succeeded over BLE on IOTWF3BC using the
   transport wrapper (the plain `81 8A 8B 96` write produced no notification on
   v10); both bulbs were connected; BLE writes were not exercised. Not worth
   adding to the core (adds `bleak`); nice optional fallback if TCP is blocked.
   Release the link when done so the vendor app can connect; `0x5a01` is a
   Zengge-range service-data UUID (raw advert not captured).
10. **Remaining unverified follow-ups:** (a) BLE writes; (b) live effect frames
    other than colorloop/colorjump and exact speed semantics; (c) capture the
    raw BLE advert/`0x5a01` service-data payload; (d) a live query on IOTWF52E
    over BLE (its GATT layout was inspected; IOTWF3BC's query was verified);
    (e) behaviour of other firmware/model variants beyond 0x35 v10.

## Addendum: lead's live follow-up (2026-12-18 22:13–22:42)

After the user powered the bulbs back on at 22:13, both returned ON, white 6/249
(6411 K), full brightness. The lead then ran writes, BLE, effect and concurrency
tests; the implementation and full user-facing details are in `briturn.py`,
`README.md` and `tests/`. Key results:

- **TCP concurrency:** six simultaneous state queries succeeded (latencies
  `[1.07, 0.07, 0.07, 0.07, 0.07, 0.04]` s); a second query succeeded in 0.06 s
  while a socket was held open, and the held socket received two identical
  14-byte replies (28 bytes) for one query. Three concurrent RGB writes all
  landed (`(255,100,0)` read back). No blocking observed.
- **Effects:** `61 25 07 0f 9c` (colorloop, 80%) produced
  `81 35 23 25 30 4f b6 ff 00 00 0a 00 f0 2c`; `61 38 07 0f af` (colorjump)
  produced `81 35 23 38 30 4f ff ff 00 00 0a 00 f0 88`. The effect frame alone
  turned an off bulb on. Power-off and power-on frames left the effect running
  (state still reported the effect while off, and it resumed). A white/CCT
  frame stopped it; on the first attempt after an effect had auto-powered an
  off bulb, the first stop frame was ignored and the second worked. State byte
  [5] varied with the effect/speed (`1→0x64`, `7→0x4f`, `31→0x07`, `50→0x64`,
  `80→0x64`, `100→0x38`) while RGB cycled, so [5] is not a stable speed
  readout. Speed mapping verified for delay 7 (80%) and delay 1 (100%);
  `colorloop` and `colorjump` are the only effects exercised live. The
  `effect` CLI command and fake-bulb tests were added.
- **BLE:** active scan found `IOTWF3BC 08:65:F0:37:E3:BE` (-71 dBm) and
  `IOTWF52E 08:65:F0:37:E5:30` (-77 dBm); `0x5a01` service data was present.
  GATT exposed `ffff` with `ff01` write and `ff02` notify. The plain
  `81 8A 8B 96` write to `ff01` produced no notification; the wrapped write
  `00 01 80 00 00 04 05 0A 81 8A 8B 96` produced a notification whose 8-byte
  transport header was followed by a JSON payload; decoding its `data` hex gave
  the 14-byte state `813523613038000000060af90fba` (white 6/249, ON). Both
  bulbs were connected; BLE writes were not exercised.
- **Calibration correction:** the earlier "3,252 K → 6,249 K" was a
  byte-pair/Kelvin mix-up. Request WW/CW `(3,252)` (6455 K nominal) read back
  `(6,249)` (6411 K) at 1, 2.2, 4 and 7 s; request 3252 K (WW/CW `218/37`) read
  back `(220,35)` (3222 K). Other stable mappings: `(6,249)` → `(8,247)`,
  `(120,40)` → `(119,39)`; RGB `(12,34,56)` → `(11,32,53)`,
  `(10,10,10)` → `(7,7,7)`, `(100,100,100)` → `(99,99,99)`,
  `(200,100,50)` → `(198,99,49)`; `(255,80,0)`, `(0,40,255)`,
  `(255,255,255)`, `(255,0)` and `(0,255)` passed exact. This is calibration,
  not a fade. The "6249 K" in the original §4 was also the `6/249` byte pair.
- **Verification:** the full 60-test suite passed including a live round-trip
  test (`tests/test_live.py`) at 22:36; an independent verifier report is in
  `VERIFY.md`. After the verifier added 35 tests and the lead hardened the live
  test's retry/polling, the final 95-test suite passed on 2026-12-18 (live run
  25.6 s). Both bulbs were restored to ON, white 6/249 (6411 K).

## Sources (specific)

- `/tmp/ha-briturn-lights` (mufl1/ha-briturn-lights @4caffed): `README.md:20-25`,
  `CHANGELOG.md:11-31`, `docs/troubleshooting.md`,
  `custom_components/briturn/protocol.py:12-35,56-129,138-260`,
  `custom_components/briturn/color.py:4-26`.
- `/tmp/ha-briturn` (jamesrom/ha-briturn @6adf209): `README.md`,
  `custom_components/briturn/protocol.py`, issue #1 (TRANSITION).
- `/tmp/research-repos/briturn-google-home` (MichaelBruck): `README.md:18-25,
  96-145`, `diagnostics/FINDINGS.md:125-190`.
- `/tmp/research-repos/flux_led` (lightinglibs/flux_led @cea6348):
  `flux_led/models_db.py:1031-1066`, `flux_led/protocol.py:1056-1062,
  1433-1448,1539-1610`, `flux_led/base_device.py:606-645,813-842,1191-1233,
  1291-1309`, `flux_led/pattern.py`, `flux_led/utils.py:97-114`; PR #438, issue
  #398, PR #423/#436.
- `/tmp/research-repos/zengge-lightcontrol` (vikstrous @3565a82):
  `README.md`, `control/protocol.go` (ModeColor 0x61, presets 0x25–0x38,
  ParseState, TCP 80/5577, UDP 48899).
- `/tmp/research-repos/lednetwf_ble` (8none1 @a9e68cd):
  `README.md`, `protocol_docs/02_manufacturer_data.md:37-40`,
  `protocol_docs/06_effect_commands.md`,
  `protocol_docs/08_state_query_response_parsing.md:36,51-58,78,121`,
  `protocol_docs/09_python_guide.md:11-13`; issues #106 (0x35 RGBCW white
  decode), #184 (0x3D / Briturn white-label).
- `/tmp/research-repos/zengge-lightbulbs`, `briturnplug`, `surplife-ble`,
  `ha-surplife-ble`: context only (same family, different versions).
