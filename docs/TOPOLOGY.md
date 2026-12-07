# AE-X (041e:32b6, ALC4082) UAC2 topology and snd-usb-audio analysis

The card's USB Audio Class 2 descriptors, and why Linux 7.3.6+ loses its volume controls.
Written 2026-12-05 from the configuration descriptor (GET_DESCRIPTOR CONFIGURATION, 1236 bytes,
cross-checked with `lsusb -v`), mainline `28a23309c8e4` and stable `v7.3.6`. The fix was
card-tested on 2026-12-07 and sent upstream (see `kernel/README.md`); what works on Linux
now is in `HARDWARE.md`.

## 1. AudioControl interface (iface 0)

AC header `09 24 01 00 02 04 cb 01 00`:
- UAC 2.00, bCategory 0x04 (Headset), wTotalLength 459.

No clock selectors, no clock multipliers, no selector units, and no processing units. Each terminal pair has its own clock source. Every clock is `08 24 0a ID 07 07 00 00`: internal programmable, SOF-synced, frequency read/write, validity read-only.

| Clock | Used by | USB interface | Direction |
|---|---|---|---|
| 0x02 | IT10 / OT18 | iface 1 (EP 0x82) | capture: card rear Mic/Line-In jack |
| 0x03 | IT11 / OT19 | iface 2 (EP 0x83) | capture: front-panel mic |
| 0x04 | IT12 / OT20 | iface 3 (EP 0x84) | capture: optical S/PDIF in |
| 0x05 | IT13 / OT21 | iface 4 (EP 0x05) | playback: front panel (Headphones) |
| 0x06 | IT14 / OT22 | iface 5 (EP 0x06) | playback: card rear HP + RCA (Speaker) |
| 0x08 | IT16 / OT24 | iface 6 (EP 0x08) | playback: coax S/PDIF out |

**All iTerminal, iMixer and iFeature strings are 0 (no names).**

### Playback paths

```
iface 4 -> IT13 (0x0d, USB stream, clk 5) --+
IT10 (mic, rear) -> FU35 (0x23) ------------+-> MU36 (0x24) -> FU29 (0x1d) -> OT21 (0x15, 0x0302 Headphones, clk 5)  [front panel]
IT11 (mic, front)-> FU38 (0x26) ------------+

iface 5 -> IT14 (0x0e, USB stream, clk 6) --+
IT10 (mic, rear) -> FU41 (0x29) ------------+-> MU42 (0x2a) -> FU30 (0x1e) -> OT22 (0x16, 0x0301 Speaker, clk 6)     [card rear HP / RCA]
IT11 (mic, front)-> FU44 (0x2c) ------------+

iface 6 -> IT16 (0x10, USB stream, clk 8) -> FU32 (0x20, mute only) -> OT24 (0x18, 0x0605 S/PDIF, clk 8)           [coax out]
```

### Capture paths

```
IT10 (0x0a, 0x0201 Mic, clk 2) -> FU26 (0x1a) -> OT18 (0x12, USB stream) -> iface 1
IT11 (0x0b, 0x0201 Mic, clk 3) -> FU27 (0x1b) -> OT19 (0x13, USB stream) -> iface 2
IT12 (0x0c, 0x0605 S/PDIF, clk 4) -> FU28 (0x1c, master mute only) -> OT20 (0x14) -> iface 3
FU26 -> XU33 (0x21, wExtensionCode 0x0bda, bmControls 0): no output terminal uses it, so it is never parsed
```

### Key descriptor bytes

| Unit | Bytes |
|---|---|
| MU36 | `10 24 04 24 03 0d 23 26 02 03 00 00 00 00 00 00` |
| MU42 | `10 24 04 2a 03 0e 29 2c 02 03 00 00 00 00 00 00` |
| FU29 | `12 24 06 1d 24 03 00 00 00 0c 00 00 00 0c 00 00 00 00` |
| FU30 | `12 24 06 1e 2a 03 00 00 00 0c 00 00 00 0c 00 00 00 00` |
| OT21 | `0c 24 03 15 02 03 0d 1d 05 04 00 00` |
| OT22 | `0c 24 03 16 01 03 0e 1e 06 04 00 00` |
| OT24 | `0c 24 03 18 05 06 10 20 08 04 00 00` |
| FU28 | `12 24 06 1c 0c 03 00 00 00 00 00 00 00 00 00 00 00 00` |
| AC interrupt endpoint | `07 05 89 03 10 00 08` |

How to read them:
- **MU36 and MU42:** bLength 16, 3 pins, bNrChannels 2, bmChannelConfig 3, iChannelNames 0, then only bmControls 00 and iMixer 00. There are **0 bytes of bmMixerControls**. The UAC2 layout needs `16 = 14 + N + 2`, so N = 0.
  - A bitmap would need ceil(6 in-ch x 2 out / 8) = 2 bytes under the channel reading, or ceil(3 pins x 2 / 8) = 1 byte under the pin reading the kernel now uses.
  - The descriptor is short either way: a fixed mixer with no controls.
- **FU29 and FU30:** master Mute (r/w), plus Volume (r/w) on channels 1 and 2.
- **FU35/38/41/44:** same layout as FU29/30.
- **FU26/27:** same layout as FU29/30.
- **FU28:** master Mute only. FU32 also has only a master mute.
- **OT21 and OT22:** connector control readable, so jack detection.
- **OT24:** connector control readable.
- **AC interrupt endpoint 0x89:** 16 bytes, bInterval 8 (16 ms). This is the UAC2 status endpoint, used for jack and control-change interrupts. snd-usb-audio handles it in `snd_usb_mixer_status_create`/`snd_usb_mixer_interrupt_v2` (mixer.c).

### Which FUs are the output volumes

- **FU30 (0x1e) = volume and mute for the card's rear outputs (OT22 "Speaker", iface 5, ES9039).** This matches Windows: Headphone Gain is SET_CUR Volume ch1/ch2 on wIndex 0x1e00 (c02).
- **FU29 (0x1d) = front-panel headphone.**
- **Windows also touches FU 0x23/0x26/0x29/0x2c (= FU35/38/41/44) at ASIO start.** These are the mic-monitor gains into the two output mixers. Windows probably mutes them (not re-checked here).
- **Mismatch to check:** FINDINGS calls FU 0x1c "Line-In". By the descriptor, FU28 sits after IT12, the S/PDIF input, and has only a master mute. Windows writes the per-channel mutes (wValue 0x0101/0x0102), which the descriptor does not declare. So Realtek's firmware does something outside the descriptor here. Linux will only expose "IEC958 In Capture Switch" (master).

## 2. Why snd-usb-audio rejects MU36 and MU42

The kernel log from 2026-11-27, kernel 7.3.6-300.fc45:

```
usb 1-1: invalid channels for MIXER UNIT 36: input=3, output=2
usb 1-1: invalid channels for MIXER UNIT 42: input=3, output=2
```

The path through the code (mainline `sound/usb/mixer.c`):
1. `uac_mixer_unit_get_channels()` (l.812): bLength 16 >= 5+3+1, so it returns bNrChannels = 2.
2. `parse_audio_mixer_unit()` (l.2568) calls `parse_audio_mixer_unit_v2()` (l.2528), whose check is:
   ```c
   if (input_pins * num_outs > 256 ||
       mixer_bitmap_overflow(desc, state->mixer->protocol, input_pins, num_outs)) {
           usb_audio_err(... "invalid channels for MIXER UNIT %d: input=%d, output=%d\n" ...);
           return -EINVAL;
   }
   ```
3. `mixer_bitmap_overflow()` (l.2360): `c` = bmControls start = `baSourceID[3+6]` = offset 14. The test `14 + (3*2+7)/8 + 2 = 17 > bLength 16` is TRUE, so the unit returns -EINVAL.

`validate_mixer_unit()` (validate.c l.35) passes: it needs 15 and the descriptor is 16 bytes. So the unit is not skipped as "invalid unit", which would return 0.

### This is a regression in 7.3.6, not an old limitation

- **What added the check:** c01fb2ed90c0, "Fix invalid UAC2/3 mixer unit matrix evaluation" (2026-10-08, `Fixes:` tag, so stable).
  - It split the parser into v1 and v2.
  - It moved the bitmap overflow into a hard -EINVAL.
  - Commit 22185ffd7b31 added only the `>256` part, which this device does not hit.
- **Where it shipped:**
  - `parse_audio_mixer_unit_v2` is absent in v7.3.1 to v7.3.5 and present in v7.3.6 (checked the gregkh stable tags).
  - The installed 7.3.3 and 7.3.4 Fedora modules lack the string; the 7.3.6 module has it.
- **How the old code behaved:** in v7.3 (l.~2440 there), on overflow the loop did `break` and then `return 0`.
  - Only pin 0 (IT13/IT14) had been parsed by then (num_ins = 2 already overflows), so the monitor FUs 35/38/41/44 got nothing.
  - But FU29/FU30 were built.
  - With patch 0001, all three pins are parsed, so the monitor FUs also appear. That is new compared with 7.3.4.
