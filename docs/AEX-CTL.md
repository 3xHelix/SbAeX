# aex-ctl: technical reference

The details behind `aex-ctl` and `install.sh`: what each command sends, how sure we are of it,
the safety rules, Linux notes, the tests and the open questions. For the short version, see the
[README](../README.md); for the card itself, [HARDWARE.md](HARDWARE.md).


`aex-ctl` sets the controls that Creative's Windows driver keeps **on the card** of the
Sound Blaster AE-X (USB `041e:32b6`, Realtek ALC4082 and ESS ES9039Q2M). It sends the same EP0
control transfers Windows sends, byte for byte and in the same order:

- the DAC **Digital Filter**;
- **rear jack** Headphone / Line-Out;
- **input 3 source** (S/PDIF In or Line-In) and **mic jack mode** (mic or line level), one byte each, plus Nexus' **Microphone / Line-In** switch, which sets both;
- **Headphone Gain**, which Windows does as a volume curve, not as a card command, and the **Line-Out volume**, which has no curve;
- **save / restore** of the settings the card forgets over S3;
- **DSD mode** (experimental).

Audio itself stays with the kernel's `snd-usb-audio`. The tool does not detach it or claim any interface.

Status: **tested on a real AE-X** (Fedora 45, 2026-12-07): status, filter (all 8 measured),
rear-jack, input-source, input-preset, save/restore (by hand, at plug-in and after S3) and
native DSD64/128/256 on the rear. The unit tests replay the Windows captures against a mock card.

`install.sh` also sets up the desktop side: a PipeWire profile that makes the **rear** output
the default (the generic USB profile plays to the front panel), and the restore at boot,
plug-in and resume.

## What works, and how sure we are

| Control | Command | Source |
|---|---|---|
| Digital Filter, all 8 | `filter` | **capture-confirmed** (c01, all 8 in c07) |
| Rear jack Headphone / Line-Out | `rear-jack` | **capture-confirmed** (c02), 10 transfers |
| Nexus Microphone / Line-In switch | `input-preset` | **capture-confirmed** (c03), including Windows' follow-up writes |
| Input 3 source S/PDIF In / Line-In | `input-source` | byte meaning **confirmed** (c26b S/PDIF In recorded, c20d Line-In loop); Nexus never sends this byte alone |
| Mic jack mic / line level | `mic-jack` | byte meaning from c03, c14, c26b and Windows' endpoint lists; Nexus never sends this byte alone |
| Headphone Gain IEM / Low / Mid / High | `hp-gain` | **capture-confirmed** (c02, Mid in c07): exact values at -24 dB |
| Rear volume, Line-Out mode | `rear-volume` | **capture-confirmed** (c21): FU30 = dB x 256 over the whole sweep |
| Save / restore (path bytes, filter, DSD intent) | `save`, `restore` | restore ends exactly like Windows' resume (c14), with the right bytes |
| DSD mode `pcm` (rear, front, coax) | `dsd-mode` | **capture-confirmed** bytes (c05 `ff 00 ff ff`, c04 `00 ff ff ff`, c18/c24 `ff ff 00 ff`) |
| DSD mode `dsd64/128/256` | `dsd-mode` | **card-tested on the rear** 2026-12-07 (clean 1 kHz DSD tone through the loop at all three); front panel DSD64/128 by ear on headphones (with the kernel patch) |
| Status (filter, DAC mute, path bytes) | `status` | read-only; the read requests are the ones Windows uses |

### Details

- **Digital Filter**: read-modify-write of ES9039Q2M (I2C 0x48) register 0x58, bits[2:0].
  - Read: `40 3D 0048 0100 [58 00]`, then `C0 3D`, which returns 1 byte.
  - Write: `40 3E 0048 0100 [58 vv]`.
  - The other bits of the register are kept.
- **Path command** (`C0 6D 0000 0006` reads 3 bytes, `40 6C 0000 0006` writes 3 bytes). Every change is a read-modify-write: the tool reads the 3 bytes, changes only its own byte, and writes all 3 back. Re-decoded 2026-12-06:
  - byte0 = rear jack: 1 Headphone, 0 Line-Out;
  - byte1 = source of input interface 3 (EP 0x84, clock 0x04, FU 0x1c): 0 S/PDIF In (optical), 1 analog Line-In;
  - byte2 = mic jack mode: 0 Mic (interface 1, FU 0x1a), 1 line level.

  **Line-In and S/PDIF In share interface 3**, so only one of them can be recorded at a time.
  - Bytes 1-2 seen on the wire: `00 00` (Nexus Microphone), `01 01` (Nexus Line-In) and `00 01` (what Windows' resume leaves). `01 00`, input 3 on Line-In with the jack at mic level, is in no capture. The allow-list refuses it, and the tool refuses any command that would produce it before writing.
  - The tool refuses to write at all if the card reads a state no capture shows.
- **Rear jack**: four steps.
  1. ESS 0x56 |= 3 (mute).
  2. ALC register 0x0103 |= 0x30.
  3. Path byte0 (read-modify-write).
  4. ESS 0x56 &= ~3 (unmute).

  If a step fails, the tool still tries the unmute.
- **`input-source spdif|line`** (byte1) and **`mic-jack mic|line`** (byte2): one path read and one path write each, nothing else. Nexus never changes these bytes one at a time, so there are no Windows follow-ups to copy. Order matters because of `01 00`:
  - to Line-In: `mic-jack line`, then `input-source line`;
  - back: `input-source spdif`, then `mic-jack mic`.
- **`input-preset mic|line-in`** is Nexus' switch, sent exactly as in c03: bytes 1-2 together (`00 00` / `01 01`), then Windows' follow-ups.
  - **line-in**: unmute FU 0x1c ch1+ch2. FU 0x1c is input interface 3's unit, used for Line-In and S/PDIF In alike (c22, c26). The descriptor gives it a master mute only, so these per-channel writes are outside the descriptor; replicated as captured.
  - **mic**: the path write twice, then twice FU 0x1a (rear mic) volume 0 dB, unmuted, plus a re-write of ALC registers 0x1700 and 0x0322 with their current values.
    - c04 and c20 show this same round at a capture-stream start. It looks like the driver's mic-path setup.
- **Headphone Gain** sends no card command. Windows replaces the rear-output volume (FU30, `21 01 wValue 0x0201/0x0202 wIndex 0x1e00`) with:
  - `v * slope - offset`, where v is in 1/256 dB, truncated toward zero.
  - IEM: 0.83529, 21 dB.
  - Low: 0.90980, 11.5 dB.
  - Mid: 0.95294, 6 dB.
  - High: unchanged.

  This reproduces c02 and c07 exactly: at -24 dB, IEM = 0xd6f4, Low = 0xdeab, Mid = 0xe322, High = 0xe800. You give the volume you'd have at High as `--base-db`. Gain only makes sense with the rear jack on Headphone; the tool warns otherwise.
- **Rear volume in Line-Out mode** has no curve. Windows sends FU30 = dB x 256 exactly, both channels, over the "Speakers" range -127.5..0 dB in 0.5 dB steps (c21: 0 dB = 0x0000, -3 dB = 0xfd00, -127.5 dB = 0x8080). The Line-In loop tracked it 1:1 down to -80 dB.
  - `rear-volume DB` sends that; `--print` only computes it. Off-grid or out-of-range values are refused.
  - On Linux it is simply `amixer -c AEX sset Speaker <dB>dB`: ALSA's dB is Windows' dB here.
  - High gain = this same mapping; the other headphone curves are unchanged.
- **Save / restore.** After S3 the card reads path `00 00 00` and comes back with ESS 0x56 = 03 (c14). Windows' own resume then writes the path **wrong**: `00 01 01` before sleep, `00 00 01` after. So the tool keeps its own copy.
  - `save` reads the 3 path bytes and the filter (ES9039 0x58 bits[2:0]) from the card. It writes them to the state file with the recorded DSD intent.
  - `dsd-mode` records the DSD intent, the last mode set per output, because the card has no read for it.
  - `restore` re-applies only what the file holds:
    1. the filter, read-modify-write of 0x58, so the upper bits are kept;
    2. all 3 path bytes in one write, inside the rear jack's wrapper (ESS 0x56 mute, ALC 0x0103 |= 0x30, path, ESS 0x56 unmute), which is how Windows' resume ends (c14). The unmute matters: the DAC comes back from S3 with 0x56 = 03;
    3. **PCM only for DSD:** every output with a recorded DSD intent gets `pcm` (one `6C wIndex 0` write each), whatever was recorded. A native DSD mode left on after a resume would turn all PCM into noise, so restore never re-enters it; native DSD is set per stream by the player (`dsd-mode`).
  - The state file is JSON, `{"format": 1, "path": "00 00 01", "filter": 0, "dsd": {"rear": "pcm"}}`. Default location: `$AEX_CTL_STATE`; as root `/var/lib/aex-ctl/state.json` (the one the boot/resume restore reads); else `$XDG_STATE_HOME/aex-ctl/state.json`, else `~/.local/state/aex-ctl/state.json`. Change it with `--state-file`. A file with a path state no capture shows is refused before the card is opened.
  - Under `--dry-run`, `save` and `dsd-mode` don't write the file.
- **DSD mode** sends one write, `40 6C 0000 0000`, 4 bytes, with one byte per USB interface:
  - byte0 = interface 4 (front panel);
  - byte1 = interface 5 (rear ES9039 HP/RCA);
  - byte2 = interface 6 (coax);
  - byte3 unused;
  - 0xff = leave that interface alone.

  Values are 0 PCM, 1 DSD64, 2 DSD128, 3 DSD256.
  - The front panel tops out at DSD128.
  - Coax refuses DSD.
  - The card has no known read for it, so `status` reports it as unknown and doesn't send one. `dsd-mode` records what you set in the state file instead (see save / restore).
  - **Native mode is the only candidate DSD path.** Values 1-3 select it, then a 32-bit stream goes on that output's alt 3 (interface 5 rear, interface 4 front).
  - Native DSD after a mode switch: wait at least 50 ms. Then play S32_LE stereo at 88.2 / 176.4 / 352.8 kHz on `hw:AEX,1` (rear). Each sample holds 4 DSD bytes, oldest byte in bits 31..24, MSB-first bits, no DoP markers (= ALSA `DSD_U32_LE`; confirmed on the card, the other byte order is garbled). Send `aex-ctl dsd-mode rear pcm` after stopping.
- **DoP is not decoded by the card**: the Line-In loop test and an ear check agree (hiss with faint music).
  - c08: DoP64/128 on the rear (24-bit 176.4 / 352.8 kHz with 0x05/0xFA markers, PCM mode) came back as ultrasonic noise at about -62 dBFS, L/R uncorrelated. A test tone came back at the right level, so music would have shown.
  - Creative's own ASIO driver converts native DSD to DoP and never sends values 1-3 (c08c), so Windows gives no proof either way.
  - Sending DoP to `hw:AEX` is not a DSD path.

### Safety

- **Allow-list.** Every transfer is checked against the request shapes seen in the Windows captures: request, wValue, wIndex, length, register numbers and allowed values. Anything else raises `RefusedRequest` and is never sent. In particular, `40 58` / `C0 59` wValue 0x38 is never sent: the AE-X refuses it (STALL).
- **Read-modify-write** wherever Windows does it.
- **Unknown values are refused** before the card is even opened.
- **`--dry-run`** sends nothing at all. Reads are answered by an offline model of the card's power-on state and marked `(assumed)`.
- **`--dry-run --live-reads`** does only the read steps on the real card and prints every write instead of sending it. The read steps are `40 3D` register select + `C0 3D`, `C0 25` and `C0 6D`.

## Install

```sh
sudo dnf install python3-pyusb        # Debian/Ubuntu: python3-usb, Arch: python-pyusb
sudo ./install.sh                     # --dry-run to see first; --uninstall / --purge to remove
systemctl --user restart wireplumber pipewire pipewire-pulse
aex-ctl status
# set the card up (rear-jack, input-preset, filter, ...), then keep it:
sudo aex-ctl save
```

What `install.sh` puts where:

| File | Does |
|---|---|
| `/usr/local/bin/aex-ctl`, `/usr/local/lib/aex-ctl/` | the tool |
| `/usr/share/alsa-card-profile/mixer/profile-sets/creative-aex.conf` + `paths/creative-aex-{rear,front,spdif}.conf` | PipeWire outputs **Rear (RCA / 3.5 mm)** (`hw:AEX,1`, hardware volume/mute), **Front Panel Headphones** (`hw:AEX,0`, jack-sensed), **S/PDIF Out** (`hw:AEX,2`); inputs **Line-In / S/PDIF In**, **Rear Mic**, **Front Panel Mic** |
| `/etc/udev/rules.d/89-aex-pipewire.rules` | use that profile set for the AE-X |
| `/etc/wireplumber/wireplumber.conf.d/51-aex-priority.conf` (WirePlumber 0.4: `/etc/wireplumber/main.lua.d/51-aex-priority.lua`) | rear is the preferred output |
| `/etc/udev/rules.d/70-aex.rules` | `aex-ctl` without root for the desktop user; starts the restore when the card appears |
| `/etc/systemd/system/aex-ctl-restore.service` | `aex-ctl restore --if-saved` |
| `/usr/lib/systemd/system-sleep/aex-ctl` | the same after every resume (S3 resets the card but doesn't re-add it) |
| `/var/lib/aex-ctl/state.json` | what `sudo aex-ctl save` stored (root's default state file; kept by `--uninstall`) |

Without root, `aex-ctl save`/`restore` use `~/.local/state/aex-ctl/state.json`; the boot and
resume restore only reads the root one, so save with `sudo`. `AEX_CTL_STATE` overrides both.

## Examples

```sh
aex-ctl status                                   # read-only
aex-ctl filter list
aex-ctl --dry-run --live-reads filter lin-fast   # real reads, write printed only
aex-ctl filter lin-fast                          # or: aex-ctl filter 2
aex-ctl rear-jack headphone
aex-ctl input-preset line-in                     # = Nexus "Line-In" (path bytes 1-2 = 01 01)
aex-ctl input-preset mic                         # = Nexus "Microphone" (00 00)
aex-ctl input-source spdif                       # record the optical input on interface 3
aex-ctl mic-jack line                            # byte2 only (00 00 -> 00 01)
aex-ctl hp-gain low --base-db -24 --print        # just the target dB
aex-ctl hp-gain low --base-db -24
aex-ctl rear-volume -24 --print                  # Line-Out mode: FU30 = -24 dB (0xe800)
sudo aex-ctl save                                # path bytes + filter: restored at boot/plug-in/resume
aex-ctl restore                                  # by hand
aex-ctl dsd-mode rear dsd64                      # EXPERIMENTAL
aex-ctl -v status                                # print every transfer afterwards
```

## Linux notes

- **UAC2 volume and mute writes need ALSA, not this tool** (confirmed on the card: EBUSY). These are the Headphone Gain, the Line-Out volume and the `input-preset` follow-ups: class requests to interface 0, which `snd-usb-audio` owns. The tool does the card-side part, then prints the matching `amixer` command, e.g. `amixer -c AEX sset Speaker -33.33dB`. The Headphone Gain levels are just Speaker volumes on Linux (measured 1:1 in Headphone mode too).
- **Kernels with the 7.3.6 stable backport have no AE-X volume controls.** "Fix invalid UAC2/3 mixer unit matrix evaluation" rejects the card's mixer units 36/42. Fix sent upstream 2026-12-07: "ALSA: usb-audio: Skip controls of UAC2/3 mixer units with short bitmap" (card-tested). Until it lands: a kernel before the backport (7.2.x, 7.3.4/7.3.5), or the patched module.
- **The card forgets its path over S3 and comes up with `00 00 00`** (rear Line-Out, input 3 = S/PDIF In, mic level): the restore at boot/plug-in/resume handles it after `sudo aex-ctl save`.
- **Headphone mode mutes the RCA outputs**; Line-Out mode drives both RCA and the rear 3.5 mm jack.
- **Output PCMs:** `hw:AEX,0` front panel (to 192k), `hw:AEX,1` rear (to 384k), `hw:AEX,2` S/PDIF out. Capture: `hw:AEX,0` rear mic, `hw:AEX,1` front mic, `hw:AEX,2` Line-In or S/PDIF In (`input-source`; S/PDIF In goes through the card's resampler, any source rate records at any rate).
- **Jacks:** all four (rear 3.5 mm out, rear mic/line, front headphones, front mic) report plug/unplug as standard UAC2 jack controls; the RCA plugs have no switch.

## Tests

```sh
python3 -m unittest
```

`tests/captures/*.ctl.pcapng` are the TestRig captures c01-c05, c14 (S3 sleep/resume) and c21 (Line-Out volume sweep), trimmed to control transfers only, with a fresh header and no host strings. `tools/trim_captures.py` rebuilds them.

The tests check:
- Each control's transfers equal Windows' for the same click, replies included.
- `restore` ends exactly like Windows' resume (c14), and `rear-volume` reproduces the whole c21 sweep.
- The allowed path values are exactly the ones Windows wrote (c02, c03, c14).
- From every captured path state, `rear-jack`, `input-source` and `mic-jack` change only their own byte, or are refused unsent.
- Set followed by get round-trips, and save/restore round-trips over a simulated S3.
- The c02/c07 gain values.
- Refusals and the allow-list.
- `--dry-run` never opens the card or writes the state file, and `--live-reads` only reads.

## Open questions

- What ALC register 0x0103 bits 0x30 mean. Windows sets them on every jack change and clears them at stream start (c05).
- FU 0x1c: Windows writes per-channel mutes, but the descriptor declares a master mute only.
- Mic jack in line mode with input 3 on S/PDIF (`00 01`): where does the jack's signal go? No analog input endpoint shows in Windows.
- On resume Windows also writes ESS registers 0x4a/0x4b (value 03, read before sleep). Their meaning is unknown, they are not in the allow-list, and `restore` doesn't send them.
- Native DSD: **works** (rear measured, front by ear) (DSD64/128/256, `dsd-mode` + 32-bit words on altset 3 as `DSD_U32_LE`); with the kernel patch in `kernel/`, players get the DSD format directly (tested with `aplay` and mpd 0.25; front panel DSD64/128 by ear). Does FU30 volume apply in DSD mode?
- Front-panel jacks: Nexus has no settings for them (detection only).
- DoP: **not decoded** (by ear: hiss with faint music); don't use DoP.
- Firmware version: Nexus shows 1.00.06.0004 but sends no request for it; no known read.

## Layout

- `aexctl/transport.py`: `Transport`, the allow-list, `DryRunTransport` and `PyUsbTransport`.
- `aexctl/mock.py`: `MockTransport`.
- `aexctl/controls.py`: `AEX`, the controls. This is UI-free, so it can later become a backend for Sound Blaster Command for Linux.
- `aexctl/state.py`: the state file for `save` / `restore`.
- `aexctl/pcap.py`: the USBPcap reader.
- `aexctl/cli.py`: the CLI.
- `install.sh`, `pipewire/`, `wireplumber/`, `udev/`, `systemd/`: the desktop integration (see Install).
- `kernel/`: the snd-usb-audio patches and how to build them.
- `docs/`: the hardware notes.
