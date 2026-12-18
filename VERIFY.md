# Independent verification -- task-3 (Briturn/Surplife 0x35 Wi-Fi bulbs)

- **Verification window:** 2026-12-18, ~22:45-23:36 +07 (Asia/Bangkok).
- **Verifier:** `verifier` (independent of the implementation author).
- **Workspace:** `/home/alessiosca/Documents/briturn-mod`.
- **Bulbs:** 192.168.1.39 (MAC `08:65:f0:37:e3:bd`, model `0x35`) and 192.168.1.40 (MAC `08:65:f0:37:e5:2f`, model `0x35`).
- **Scope of this report:** the user's question ("can the bulbs be controlled from this Linux PC, and how?"), the README/briturn.py/tests/research.md, the offline and live suites, a live CLI matrix on both bulbs, protocol/checksum checks, code edge cases, and the final bulb state.

## Verdict

**Yes -- the bulbs can be controlled from this Linux PC over the LAN, with no iOS app or cloud involved.** The tool works against both real bulbs: discovery, status, power, toggle, RGB colour, white CCT, brightness, and built-in effects all succeeded, with readback from the bulbs as ground truth. The user's question is answered by `README.md` (answer: yes, Wi-Fi TCP 5577; the app is only needed for initial Wi-Fi onboarding and optional cloud use).

Everything that was exercised passed, **with two caveats that must be stated plainly**:

1. **The live suite did not have a clean run during this verification.** Two runs each ended with one failure on 192.168.1.40 (details in "Live suite" below); the other 59 tests passed in both runs. Both failures were transient readback states and could not be reproduced by direct replay on .40; .39 passed both times. The lead confirmed no concurrent writes during the first failure window. Neither failure left a bad final state (the test restores in `finally`).
2. **Some defects found in the CLI/docs were fixed by the lead during verification** and re-checked by me (section "Defects"); they are not open. Two low-severity hardware/UX observations remain open (black RGB, brightness-during-effect), plus residual risks listed at the end.

I did not edit `briturn.py`, `README.md`, `research.md`, or the existing tests. My only writes are this file and the new `tests/test_verify.py`.

## Test suites

| Suite | Command | Result |
|---|---|---|
| Offline (original suite, before my tests) | `python3 -m unittest discover -s tests -p 'test_*.py'` | Ran 60 tests in 1.649 s; OK (skipped=1). Also re-run after the lead's fixes: Ran 60 tests in 1.673 s; OK (skipped=1). |
| Live (run 1, before the lead's `test_live.py` poll/retry change) | `BRITURN_LIVE=1 python3 -m unittest discover -s tests -v` | **Ran 60 tests in 24.480 s; FAILED (failures=1)** -- `tests/test_live.py:100`, subtest `host='192.168.1.40'`: `AssertionError: 96 not less than or equal to 4` (restore readback cw); 59 other tests passed. .40 was left ON white ww=4 cw=153 (raw `81 35 23 61 30 50 00 00 00 04 0a 99 0f 70`); .39 was left 8/247. |
| Live (run 2, after the lead's poll/retry change; started 23:29:14, ended 23:29:39) | `BRITURN_LIVE=1 python3 -m unittest discover -s tests -v` | **Ran 60 tests in 25.362 s; FAILED (failures=1)** -- `tests/test_live.py:98`, subtest `host='192.168.1.40'`: `AssertionError: 72 not less than or equal to 2` (CCT readback ww; mode was white, ww differed from 120 by 72); 59 other tests passed. .40 was restored to its original RGB (255,0,0). |
| Offline (full suite including my `tests/test_verify.py`, final) | `python3 -m unittest discover -s tests -p 'test_*.py'` | **Ran 95 tests in 2.718 s; OK (skipped=1)** (wall 2.853 s). 60 existing + 35 new verifier tests. |

### Live-suite failure analysis (honest)

- **Run 1 failure:** .40's screenshots of the restore readback showed `cw=153` against original `249` (difference 96, tolerance 4). `.39` restored correctly (8/247). The test had started .40 from 6/249 and passed every intermediate step; only the final restore readback was intermediate (`4/153`, total 157 -- between the preceding `120/40` total 160 and the restore total 255). Direct manual replay of the full live-test sequence on .40 (RGB 255,80,0 -> CCT 120,40 -> off -> on -> CCT 6,249) read back 8/247 at 1.0, 2.1, 3.5 and 5.0 s. The lead confirmed they did **not** write to the bulbs between 22:42:17 and 22:57:31 (only read-only `status`), so this was not a concurrent-writer collision.
- **Run 2 failure:** after the lead added `_wait_until` polling (4 s) and a one-time restore retry in `tests/test_live.py:45-57,129-139`, the test failed earlier, at the mid-test CCT check (`tests/test_live.py:98`), with the white-mode readback 72 counts away from the requested ww=120 (so ww was 48 or 192). A direct replay of the immediately preceding sequence on .40 (RGB 255,80,0 -> 2.1 s -> CCT 120,40) returned white `ww=119, cw=39` at 2.1 s and stayed there; the same CCT write from RGB (255,0,0) also gave 119/39.
- **Conclusion:** transient firmware readback behavior on .40, not a persistent functional defect. I could not reproduce either failure manually. The README documents settling of ~1.5-2 s and occasional ignored frames, and notes calibration after 1-7 s; the test's 4 s poll may still be shorter than a slow transition. `.39` never failed. The live suite should be considered **flake-prone on .40** until a longer settle/retry or a retry-on-assertion is confirmed in further runs. I did not change `tests/test_live.py` (lead's scope).

## Live CLI matrix (both bulbs, real hardware)

All commands below were run from `/home/alessiosca/Documents/briturn-mod`; every one exited 0 unless noted. "Readback" is the state returned by the bulb in the same command (`--wait`), and was confirmed with `status`.

- `./briturn.py discover` -- 1.442 s, found both bulbs with MACs, model 0x35, states; exit 0.
- `./briturn.py discover --subnet 192.168.1.0/26` -- 0.747 s, found both; exit 0.
- `./briturn.py status` (auto-discovery), `status --host 39,40`, `status --host 39 --host 40`, `status --json --host 39,40` -- all exit 0; JSON parsed as documented (fields and 14-byte raw frame). README example JSON is internally consistent (raw `... 6/249 ... e6`).
- `./briturn.py off --host 39,40 --timeout 2 --wait 2.2` -- readback power=OFF for both; `status` confirmed.
- `./briturn.py on --json --host 39 --wait` -- readback power=ON; JSON has `action`, `ok`, `results[].state`.
- `./briturn.py toggle --host 40 --wait` (twice, exact README example) -- first "was OFF; toggled ON", second "was ON; toggled OFF"; readback confirmed both times. (This is the README command example requested.)
- `./briturn.py color '#ff5000' --host 39,40 --timeout 2 --wait 2.2` -- readback RGB (255,80,0) on both.
- `./briturn.py color 'red' --host 39 --brightness 60 --timeout 2 --wait 2.2` -- channels (153,0,0), readback (153,0,0) 60%.
- `./briturn.py color '12,34,56' --host 40 --timeout 2 --wait 2.2` -- readback (11,32,53), exactly the README's calibration example.
- `./briturn.py color '#ff8800' --host 40 --wait` (README example) -- readback (255,136,0).
- `./briturn.py color '#000000' --host 39` -- see open observation O1.
- `./briturn.py white --kelvin 4000 --brightness 100 --host 39,40 --timeout 2 --wait 2.2` -- readback ww=169 cw=86, 3982 K.
- `./briturn.py white --kelvin 6455 --brightness 100 --host 39,40 --timeout 2 --wait 2.2` -- readback 6/249, 6411 K on both (request 3/252 -> 6/249, as README says).
- `./briturn.py white --kelvin 3000 --brightness 40 --host 39 --timeout 2 --wait 2.2` (README example) -- readback 95/6, 2926 K, 40%.
- `./briturn.py brightness 30 --host 39 --timeout 2 --wait 2.2` -- readback 69/4, 29%, 2908 K (preserved CCT).
- `./briturn.py brightness 50 --host 39` on static RGB (76,255,0) -- sent (38,128,0), readback (38,127,0) 50% (calibration/rounding).
- `./briturn.py off --host 40` then `brightness 40 --host 40` -- readback rgb (102,102,102), 40%, ON ("turned on at 40%", preserved colour) -- brightness does not leave the bulb off.
- `./briturn.py effect colorloop --speed 80 --host 39 --wait` -- readback effect=colorloop(0x25), mode=rgb, 100%.
- `./briturn.py effect colorjump --speed 100 --host 40 --wait` -- readback effect=colorjump(0x38), mode=rgb, 100%.
- Effect stop via `color 'red'` on .40 -- readback mode=rgb (255,0,0), effect gone, first attempt.
- Effect stop via `white --kelvin 4000 --brightness 80` after `off` -> `effect colorloop` on .39 -- effect auto-powered the bulb ON; the white command stopped it on the first attempt (readback mode=white, 135/68, 80%).
- `off` while a colorjump effect was running on .40 -- readback stayed OFF but still reported `effect=colorjump(0x38)`; `on` resumed the effect; `color 'red'` then stopped it. This confirms the README's power-off/on/effect behavior.
- `effect colorloop --speed 0 --host 39 --wait 2.2` (lead's speed-0 fix, re-checked live) -- accepted, message "at speed 0%", readback effect=colorloop(0x25), 100%; stopped with `white --kelvin 4000 --brightness 80` (readback white 135/68, 80%).
- Error paths: `status --host 192.168.1.250 --timeout 0.5 --json` -> exit 1 with JSON `{"bulbs": [], "errors": [{"host": "192.168.1.250", "error": "could not talk to ...: timed out"}]}`; `on --host 39 --timeout 0` -> exit 2; `color notacolour` -> exit 2; `brightness 0` -> exit 2; `effect colorloop --speed 101` -> exit 2; `white --kelvin 2000` -> exit 2; `discover --subnet 10.0.0.0/16` -> exit 1. (Some of these are also covered by the new offline CLI tests.)

### Brightness / effect / zero edge cases (task item 4)

- **Effect running:** `brightness 50` while colorloop was running sent an RGB frame, cleared the effect (effect gone from readback), but the readback 2.2 s later showed the effect's last colour at 100% (`rgb=(76,255,0)`, brightness 255/255), not 50%. Sending `brightness 50` again on that static RGB state correctly gave `(38,127,0)` at 50%. The README claim "a `brightness` command stops the effect" is accurate; the level can be overridden by the effect's last frame, so re-send brightness after an effect stops for a reliable level (O2).
- **OFF state:** brightness on an OFF RGB bulb turns it ON and preserves the colour while scaling (verified live, (128,64,0) request at 50% from (255,128,0); readback matched with calibration).
- **Zero state:** live hardware did not produce an RGB `(0,0,0)` state through the CLI (O1), but the unit tests cover the code paths: RGB black -> `brightness` sends a white 4000 K fallback (levels `(84,44)` at 50%); white `ww=cw=0` -> default 4000 K fallback; `kelvin_to_ww_cw(4000, 0)` -> `(0,0)`.
- **State restore:** live suite restores original state in `finally`; both runs left the bulbs ON and functional (run 1 left .40 at 4/153 pending manual restore; run 2 restored .40). I restored both to 6/249 at the end.

## Protocol / frame verification (independent)

I recomputed every checksum with my own `sum(bytes) & 0xff` (not via the tool's code) for all README vectors and the live state frames; all matched:

- `7123f084` power ON (body sum 0x184 & 0xff = 0x84), `7124f085` power OFF, `818a8b96` query.
- RGB `(255,80,0)` -> `31 ff 50 00 00 00 f0 0f 7f`; CCT `(3,252)` -> `31 00 00 00 03 fc 0f 0f 4e`; colorloop speed 80 -> `61 25 07 0f 9c`; colorjump speed 100 -> `61 38 01 0f a9`.
- Effect speed mapping: `speed_to_delay(0)=31`, `(100)=1`, `(80)=7`, `(50)=16`; `effect_frame(0x25,0)` = `61 25 1f 0f b4`; `effect_frame(0x25,100)` = `61 25 01 0f 96`; unknown effect id raises.
- Live state frames: README example `81 35 23 61 30 64 00 00 00 06 0a f9 0f e6`; observed live `81 35 23 61 30 4f 00 00 00 08 0a f7 0f d1` and `... 30 50 ... d2`; final .39 `81 35 23 61 30 07 00 00 00 06 0a f9 0f 89`; final .40 `81 35 23 61 30 64 00 00 00 06 0a f9 0f e6` -- all 14 bytes, all checksums valid, parse correctly (modes, power, ww/cw, kelvin). The first byte 0x81, model 0x35, power 0x23/0x24, mode flag 0xf0/0x0f, and the model-independent field checks match README's layout table.
- `parse_state` rejects: short (<14), wrong header, wrong checksum, invalid power byte, invalid mode flag; accepts and truncates trailing bytes; `BulbState` derives brightness/kelvin/effect as documented.

## README claims checked

- **Answer to the user (PC control, Wi-Fi TCP 5577, app not required):** verified live. README requirements (Linux + `iproute2`) match the test machine; `ip`-based discovery/MAC lookup worked. (Stock macOS without `ip` is documented as needing explicit `--host`; not tested here.)
- **Calibration/quantisation examples:** independently observed `(12,34,56)->(11,32,53)`, 6455 K -> `(6,249)` 6411 K, 4000 K -> `(169,86)` 3982 K, 3000 K/40% -> `(95,6)` 2926 K, exact saturated values `(255,80,0)`, `(255,136,0)`, `(255,0,0)`, `(255,136,0)`; all consistent with README.
- **Effect start/stop, power-off behavior, "use white/color to stop", retry advice:** verified start/stop and power behavior; **the retry itself was not observed** -- every stop I sent worked on the first attempt, including from an auto-powered-off bulb. The retry statement is a conservative claim and was not contradicted. Effect frames carry no brightness; effects ran at 100% (255/255). Byte 5 varied between `.39` (`07`) and `.40` (`64`) in the final state, confirming README's "not a stable speed readout".
- **Frame examples and checksums:** all verified above.
- **`--speed` range, JSON shapes, exit codes:** the earlier doc/code mismatches were fixed by the lead and re-checked (below).

## Defects and findings

Severity labels: Medium = breaks scripted/JSON use; Low = doc/UX/edge; Info = observation.

| # | Severity | Finding | Reproduction / evidence | Status |
|---|---|---|---|---|
| D1 | Medium | `status --json` with an invalid `--host`/`--subnet` exited 1 but printed **no JSON** (only stderr), because `expand_hosts` was called outside the try/except. `status --json --host 300` and `status --json --host 39 --subnet bogus` had empty stdout. | `./briturn.py status --json --host 300`; `./briturn.py status --json --host 39 --subnet bogus` (before fix) | **Fixed by lead**; re-verified: both now exit 1 and emit `{"bulbs": [], "errors": [{"host": ..., "error": ...}]}` on stdout with empty stderr. `on --json --host 300` now emits `{"action": "on", "ok": false, "error": ..., "results": []}`. Regression tests in `tests/test_verify.py` (`CliErrorHandlingTests`). |
| D2 | Low | `discover --json` on a discovery failure used top-level `"error": ...`, not the documented `"errors": [...]` list. | `./briturn.py discover --json --subnet 10.0.0.0/16` (before fix) | **Fixed by lead**; re-verified: now emits `{"bulbs": [], "errors": [{"host": "10.0.0.0/16", "error": "--subnet ... too large ..."}]}` exit 1. |
| D3 | Low (doc/UX) | README said effect `--speed 0-100`, but the CLI rejected 0 ("brightness must be between 1 and 100"). | `./briturn.py effect colorloop --speed 0 --host 39` (before fix); `_percent` used for `--speed`. | **Fixed by lead**: `_speed_percent` accepts 0-100; live re-check `effect colorloop --speed 0 --host 39 --wait 2.2` accepted (message "speed 0%"; readback effect=colorloop(0x25)); frame/delay unit tests at 0/100. Brightness remains 1-100 by design (`brightness 0` -> exit 2). |
| D4 | Low (doc) | README said exit 2 on CLI usage errors while invalid `--host`/`--subnet` returned 1; README's JSON "query commands" sentence did not match the `discover` error shape. | Invalid host/subnet -> exit 1; unknown flags/out-of-range -> exit 2; observed `discover --json` shape. | **Fixed in README by lead**: now documents exit 1 for network/parse/invalid-address and 2 for argparse errors, and the `errors` list shape. Re-verified with the new tests (usage errors exit 2; invalid address exit 1). |
| O1 | Low (hardware quirk, open) | `color '#000000'` does not produce a black lamp. From RGB mode the frame appeared to be ignored (readback stayed the previous `(153,0,0)` after 2.2 s); from white mode it produced white mode with `ww=cw=0`, brightness 0, `cct=?`. A following CCT `(3,252)` on .40 read back `rgb=(255,255,255)` once, then subsequent commands behaved normally. | `./briturn.py color '#000000' --host 39` from RGB (153,0,0): readback unchanged; from white 4000 K on .40: readback `mode=white cct=? brightness=0/255`; the next 6455 K command read back `mode=rgb rgb=(255,255,255)` on .40. | **Open**, hardware/firmware behavior; tool faithfully reports it and no `color '#000000'` claim is made in README beyond accepting the value. Not a control failure. `brightness` has a defensive white fallback for RGB black (unit-tested). |
| O2 | Low (UX/doc, open) | `brightness 50` sent while an effect is running stops the effect (effect flag clears) but the immediate readback showed the effect's last colour at 100%, not the requested 50%; a second `brightness` on the now-static state applied correctly. | `effect colorloop --speed 80` then `brightness 50` on .39: readback `effect` gone but `rgb=(76,255,0)` 100%; next `brightness 50` gave `(38,127,0)` 50%. | **Open**; README's "brightness stops the effect" is true, but for a reliable level you may need to resend brightness after the effect stops. |
| O3 | Info (residual) | `--host` shorthand with a `/23` subnet uses only the first three octets of the network address (`_base_prefix`), so `--host 39 --subnet 192.168.0.0/23` resolves to 192.168.0.39, not the .1.39 side. | `expand_hosts(["39"], "192.168.0.0/23") == ["192.168.0.39"]` (documented by a test). | **Open**; README only promises `--subnet` for discovery and max `/22`; recommend full IPs when not on a `/24`. |
| O4 | Info (test hygiene) | The live suite is flake-prone on .40: two runs, two different single transient failures (restore cw; mid-test CCT ww), neither reproducible manually; only .40 affected. `tests/test_live.py` now polls up to 4 s and retries the restore once; a slow transition longer than 4 s would still fail. | Run 1 at ~22:52 (24.480 s) and run 2 at 23:29 (25.362 s): both `FAILED (failures=1)` with 59 other tests passing. | **Observed, open**; root cause not proven. Recommend a longer settle/poll or a retry around the CCT assertion on .40. |

### Code review notes (no defects found beyond the above)

- Frame length/checksum validation: `parse_state` enforces `<14` rejection, `0x81` header, checksum over the first 13 bytes, power byte 0x23/0x24, and mode flag 0xf0/0x0f; trailing bytes are truncated. Verified by tests.
- `--host` handling: comma/semicolon/whitespace splitting, `.N` shorthand, dedupe, full IPv4, `all`/`*` => discovery canonical; octets 1-254 enforced; invalid subnet raises before network use. `_base_prefix` caveat under O3.
- Retries: writes retry once on a failed connection (idempotent), queries retry once; verified through the existing fake-bulb tests and the live timeout check; no retry on a successful write (writes are unacknowledged).
- Discovery probe timeouts: `SCAN_TIMEOUT=0.65`, `SCAN_WORKERS=128`, max `/22` (1022 addresses); auto-discovery run completed in 1.442 s; custom `/26` in 0.747 s.
- JSON output/exit codes: re-checked after the lead's fixes; all JSON paths are parseable, `--json` failures return exit 1, argparse usage errors exit 2, and `cmd_write` aggregates per-host failures (`ok: false`).
- `brightness` when effect/OFF/zero: covered by the mock-based `BrightnessActionTests` and live tests; see O2/O1 and the zero-state discussion.
- State restore: live test saves original power/mode/colour, restores in `finally`, and retries once; run 2 left .40 at its original RGB (255,0,0). Manual final restore separately verified.
- Effect frame construction: `61 <id> <delay> 0f <sum>`; delays 1-31; verified 0/80/100 speeds and both README effect vectors.

## Residual unverified risks

- Only the 0x35/SIMPLE model on a 192.168.1.0/24 LAN was tested. Other models/IDs, IPv6, and subnets other than `/26` (custom) and `/24` (default) are unverified live.
- Effects other than `colorloop` (0x25) and `colorjump` (0x38) are unverified live (README says "same family, best-effort").
- The live flake on .40 (O4) has no proven root cause; repeated clean live runs would strengthen confidence. Test tolerance for CCT is 2 while README notes `(120,40)->(119,39)`; a 4 s poll may still be marginal.
- `color '#000000'` (O1) and brightness-during-effect (O2) are firmware/UX quirks; no code change claimed to fix them.
- App/cloud interference is assumed (last-writer-wins) from README/research, not measured during this verification (the app was not driven concurrently).
- No network-loss, half-open-socket, or long-run soak test beyond the existing fake-bulb and timeout tests.

## Final bulb state (verified at 23:36:32 +07, after restoration)

Command used for restoration and verification, as requested:

```
./briturn.py white --kelvin 6455 --brightness 100 --host 39,40 --timeout 2 --wait 2.2
./briturn.py status --host 39,40
```

Result (both bulbs, readback and status agree):

| Bulb | MAC | Power | Mode | CCT | ww/cw | Brightness | Raw frame |
|---|---|---|---|---|---|---|---|
| 192.168.1.39 | `08:65:f0:37:e3:bd` | ON | white | 6411 K | 6 / 249 | 255/255 (100%) | `81 35 23 61 30 07 00 00 00 06 0a f9 0f 89` |
| 192.168.1.40 | `08:65:f0:37:e5:2f` | ON | white | 6411 K | 6 / 249 | 255/255 (100%) | `81 35 23 61 30 64 00 00 00 06 0a f9 0f e6` |

No effect is running on either bulb. (The 6455 K request maps to readback 6/249, as documented.) `.39`'s byte 5 is `0x07` and `.40`'s is `0x64`, illustrating that byte 5 is not a stable speed/state readout.

## Files added by the verifier

- `tests/test_verify.py` -- 35 offline regression tests: protocol vectors/checksums (including speed 0/100), state parsing/bounds/flags, Kelvin/WW-CW and RGB scaling vectors, colour parsing, host expansion/invalid inputs, brightness action edge cases (off/black/zero-white/effect), and CLI JSON error shapes/exit codes. All 35 pass in the final offline run (95 tests total, OK).
- `VERIFY.md` -- this report.

## Post-verification note (lead, 2026-12-18 23:52 +07)

This note is the lead's addendum to the verifier's report, not part of the
independent verdict. After the verifier's two failing live runs, the lead
hardened `tests/test_live.py` further: every exercise write now polls up to
5 s and is retried once on a mismatched readback (`_send_and_wait`), and the
restore does the same. A full re-run against both real bulbs then passed:

```
BRITURN_LIVE=1 python3 -m unittest discover -s tests -v
Ran 95 tests in 25.577s
OK
```

The run left both bulbs in the white state (the restore's tolerance permits
the 8/247 readback produced by a 6/249 request); the lead then restored them
with `white --kelvin 6455 --brightness 100 --host 39,40 --timeout 2 --wait 2.2`
and confirmed at 23:51 both are **ON, white, 6411 K, ww=6 cw=249, 255/255**.
The verifier's D1-D4 are fixed, O1-O3 are documented in README, and O4 (the
.40 live flake) is mitigated by the retry/poll change; its root cause is still
unproven.
