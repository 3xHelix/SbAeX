# Sound Blaster AE-X: how the card works, and what works on Linux

The AE-X (Creative SB1960) is **not** an HD-Audio card like the AE-9/AE-7. It is a USB Audio
Class 2 device (USB `041e:32b6`) on a PCIe card: a USB host controller on the card, a Realtek
ALC4082 USB audio chip, and an ESS ES9039Q2M DAC for the rear outputs. Linux drives it with the
standard `snd-usb-audio` driver. Creative's card-side settings are a handful of vendor requests,
which `aex-ctl` sends.

Everything below was checked on a real card: Windows behaviour from USB captures of Creative's
own software (Nexus) on a test PC, Linux behaviour on the same card under Fedora 45
(2026-12-07), with an analog loop (rear RCA out -> the card's Line-In) for measurements.

## Linux status

| Thing | Status |
|---|---|
| Playback, rear (RCA + 3.5 mm) | works, 44.1-384 kHz, 16/24/32-bit |
| Playback, front-panel headphones, S/PDIF (coax) out | works (front to 192 kHz) |
| Recording: rear mic, front mic, Line-In, S/PDIF (optical) In | works, to 192 kHz; S/PDIF In goes through the card's resampler (any source rate, any capture rate) |
| Hardware volume and mute | works on kernels before the 7.3.6 stable backport, and with the fix in `kernel/` (sent upstream) |
| Jack detection (rear 3.5 mm out, rear mic/line, front headphones, front mic) | works (standard UAC2 jack controls); the RCA plugs have no switch |
| Desktop default output | the generic profile plays to the **front panel**; `install.sh` adds a profile that makes the rear the default |
| Digital filter, rear jack mode, input source, mic jack mode | `aex-ctl` (all 8 filters measured: each really changes the DAC) |
| Settings after boot / plug-in / suspend | the card forgets them; `install.sh` restores them (after `sudo aex-ctl save`) |
| Native DSD64/128/256 (rear) | works: with the kernel patch in `kernel/` any player can use `DSD_U32_LE` (tested); without it by hand (`aex-ctl dsd-mode` + raw 32-bit words) |
| DoP | **not decoded** by the card (hiss with faint music): don't use it |
| Small buffers | 5 ms buffer, 3 minutes at 48 kHz: 0 underruns |
| Effects (Acoustic Engine, Scout, CrystalVoice, EQ) | Windows-side processing; nothing is sent to the card |

## USB layout

| ALSA device | Interface | What |
|---|---|---|
| playback `hw:AEX,0` | 4 | front-panel headphones (FU 29, "Headphone"), to 192 kHz |
| playback `hw:AEX,1` | 5 | rear RCA + 3.5 mm, ES9039 (FU 30, "Speaker"), to 384 kHz |
| playback `hw:AEX,2` | 6 | coax S/PDIF out (FU 32, mute only) |
| capture `hw:AEX,0` | 1 | rear mic |
| capture `hw:AEX,1` | 2 | front-panel mic |
| capture `hw:AEX,2` | 3 | Line-In **or** S/PDIF In (one at a time, chosen by the path command) |

Interface 4 and 5 altsets: 1 = S16, 2 = S24_3LE, 3 = S32_LE (or native DSD, below).
All playback endpoints are adaptive, all capture endpoints async; there is no feedback endpoint.
Interrupt endpoint 0x89 reports jack changes (UAC2 connector control, entities 0x16 rear out,
0x0a rear mic, 0x15 front headphones, 0x0b front mic). Descriptor details: `TOPOLOGY.md`.

## Vendor requests (what Nexus sends)

All on EP0, device recipient. `aex-ctl` only ever sends these shapes.

**Path: `C0 6D` (read) / `40 6C` (write), wValue 0, wIndex 6, 3 bytes**
- byte 0: rear jack mode. 1 = Headphone (the RCA outputs are muted), 0 = Line-Out (RCA and 3.5 mm).
- byte 1: what interface 3 records. 0 = S/PDIF In, 1 = Line-In.
- byte 2: rear mic jack level. 0 = mic, 1 = line.
- Nexus "Microphone" = bytes 1-2 `00 00`, "Line-In" = `01 01`.
- The card powers up, and comes back from suspend, with `00 00 00`.
- Windows changes byte 0 inside a DAC mute (ESS register 0x56 bits 0-1), and re-derives byte 1
  from the rear mic jack: plugged = Line-In, empty = S/PDIF In.

**DAC registers: `40 3D` (select) + `C0 3D` (read) / `40 3E` (write), wValue 0x0048 (ES9039 at I2C 0x48), wIndex 0x0100**
- register 0x58 = `0xb8 | n`: digital filter n (0 Minimum Phase, 1 Linear Apodizing Fast,
  2 Linear Fast, 3 Linear Fast Low-Ripple, 4 Linear Slow, 5 Minimum Fast, 6 Minimum Slow,
  7 Minimum Slow Low Dispersion).
- register 0x56 bits 0-1: DAC mute. The firmware mutes and unmutes it around streams itself.

**DSD mode: `40 6C`, wValue 0, wIndex 0, 4 bytes**
- byte 0 = interface 4 (front), byte 1 = interface 5 (rear), byte 2 = interface 6 (coax),
  byte 3 = `ff`; `ff` = leave unchanged.
- 0 = PCM, 1 = DSD64, 2 = DSD128, 3 = DSD256. Rear DSD64 = `ff 01 ff ff`, back to PCM = `ff 00 ff ff`.
- In DSD mode, altset 3 carries DSD as 32-bit words at bit rate / 32 (DSD64 = 88200 Hz), in ALSA's
  `DSD_U32_LE` layout: each little-endian 32-bit word holds 4 DSD bytes, oldest in the top byte,
  bits MSB first. Tested on the rear at DSD64/128/256 (the other byte order is garbled).

**ALC registers: `C0 25` (read) / `40 24` (write), wIndex = register, 1 byte**
- Windows touches 0x0103 (bits 0x30 at jack changes), 0x0321 and 0x1700 (mic). Meaning unknown;
  `aex-ctl` only repeats Windows' exact sequences.

**Volumes** are standard UAC2 Feature Unit requests: FU 30 rear = dB x 256, -127.5..0 dB in
0.5 dB steps, 1:1 at the analog output (Line-Out and Headphone mode alike). Nexus' Headphone Gain
(IEM/Low/Mid/High) is only a different FU 30 volume, not a card setting. On Linux these are the
ALSA mixer controls (`snd-usb-audio` owns interface 0).

## Not found
- **Firmware version:** Nexus shows it (e.g. 1.00.06.0004) without sending any request; the
  driver reads it at device start. No known read.
- **ESS registers 0x4a/0x4b**, written by Windows at resume: meaning unknown, not sent.
