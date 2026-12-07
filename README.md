# SbAeX: the Sound Blaster AE-X on Linux

The Creative Sound Blaster AE-X already plays on Linux: it's a USB audio device on a PCIe card,
and Linux's standard USB audio driver runs it. What's missing are the things Creative's
Windows software does for you. This repo fills those in:

- **Your speakers are the default output.** Out of the box the desktop plays to the front-panel
  jack, so the rear RCA / 3.5 mm outputs stay silent. The installer fixes that.
- **The card's own settings:** the DAC filter, the rear jack as Headphone or Line-Out,
  Line-In or S/PDIF In, the mic jack level, and native DSD, through `aex-ctl`.
- **Your settings survive** boot, re-plugging and sleep. The card forgets them on its own.
- **Kernel fixes:** volume and mute for kernels 7.3.6 and newer, and native DSD for music players.

Tested on a real AE-X. Not affiliated with Creative.

## What works

| | |
|---|---|
| Playback: rear (RCA + 3.5 mm), front panel, S/PDIF out | ✅ rear up to 384 kHz |
| Recording: mics, Line-In, S/PDIF in | ✅ up to 192 kHz |
| Hardware volume and mute | ✅ on most kernels; 7.3.6 and newer need the [kernel fix](kernel/README.md) |
| Plug detection on all four 3.5 mm jacks | ✅ |
| DAC filters, jack modes, input select | ✅ with `aex-ctl` |
| Settings kept over boot, re-plug and sleep | ✅ with `install.sh` |
| Native DSD64 / 128 / 256 | ✅ with the [DSD kernel patch](kernel/README.md) (e.g. mpd with `dop "no"`), or by hand with `aex-ctl` |
| DoP | ❌ the card doesn't decode it. Use native DSD, or let your player convert DSD to PCM |
| Acoustic Engine, Scout Mode, CrystalVoice, EQ | Windows software effects. The card never did these itself |

## Install

You need Python 3 and pyusb:

```sh
sudo dnf install python3-pyusb        # Debian/Ubuntu: sudo apt install python3-usb
                                      # Arch: sudo pacman -S python-pyusb
git clone https://github.com/3xHelix/SbAeX && cd SbAeX
sudo ./install.sh
systemctl --user restart wireplumber pipewire pipewire-pulse
```

Your sound settings now show **Rear (RCA / 3.5 mm)**, **Front Panel Headphones** and
**S/PDIF Out**, with the rear selected.

To remove it: `sudo ./install.sh --uninstall`.

## Using it

```sh
aex-ctl status                  # what the card is set to
aex-ctl rear-jack headphone     # or: lineout (the RCA outputs only play in Line-Out mode)
aex-ctl input-preset line-in    # or: mic. What the rear Mic/Line-In jack is used for
aex-ctl input-source spdif      # record the optical input instead of Line-In
aex-ctl filter list             # the 8 DAC filters; e.g. aex-ctl filter lin-slow
sudo aex-ctl save               # keep these settings: put back at boot, re-plug and after sleep
```

Volume and mute are your normal desktop controls.

## More

- [docs/AEX-CTL.md](docs/AEX-CTL.md): every `aex-ctl` command in detail, what the installer puts
  where, the safety rules, and the tests.
- [docs/HARDWARE.md](docs/HARDWARE.md): how the card works, its USB layout and the requests it
  understands.
- [docs/TOPOLOGY.md](docs/TOPOLOGY.md): the USB descriptors, and why kernel 7.3.6 lost the volume
  controls.
- [kernel/README.md](kernel/README.md): the two kernel patches, and how to build them.

License: GPL-2.0 ([COPYING](COPYING)).
