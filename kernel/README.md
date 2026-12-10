# Kernel patches for the Sound Blaster AE-X (snd-usb-audio)

Both are against the sound tree's `for-next` (late 2026) and were tested on a real AE-X.
They are independent of each other; 0002 also applies on top of 0001.

## 0001: volume and mute are back (accepted upstream)

"ALSA: usb-audio: Skip controls of UAC2/3 mixer units with short bitmap"

Since the stable backport of "Fix invalid UAC2/3 mixer unit matrix evaluation" (7.3.6, and the
LTS kernels that took it), `snd-usb-audio` rejects the AE-X's mixer units 36 and 42, and with them
the volume and mute of both analog outputs: the card logs `invalid channels for MIXER UNIT 36`
and the desktop has no hardware volume. This patch treats a too-short mixer bitmap as "no mixer
controls" instead of an error. Tested: the 7.3.6 driver reproduces the bug on the card; with the
patch every control is back, plus the mic-monitor controls, and volume steps and mute measure
right through an analog loop.

Accepted by the ALSA maintainer (December 2026), so it will reach mainline and, from there, the stable
kernels. Until it is in your kernel: a kernel without the backport (7.2.x, 7.3.4, 7.3.5) has the
controls, or build the patch yourself (below).

## 0002: native DSD for players (sent upstream 2026-12-09)

"ALSA: usb-audio: Add native DSD support for Creative Sound Blaster AE-X"

Adds `DSD_U32_LE` at 88200/176400/352800 Hz (DSD64/128/256; front panel DSD64/128) to the 32-bit
altsetting of the front and rear outputs, and sends the card's DSD/PCM mode request when a
stream is set up, and PCM mode again when it closes. Tested on the rear through an analog loop: `aplay -f DSD_U32_LE`
plays clean DSD64/128/256, wrong DSD rates are refused, and PCM right after DSD is normal.
Front panel: DSD64/128 checked by ear on headphones. Players then use native DSD directly. Tested with **mpd 0.25**: with `dop "no"` on `hw:AEX,1`
it picks `DSD_U32_LE` by itself and plays DSD64/DSD128 `.dsf` files clean:

```
audio_output {
    type   "alsa"
    name   "AE-X rear"
    device "hw:AEX,1"      # front panel: hw:AEX,0 (DSD64/128)
    dop    "no"
}
```
Without it: `aex-ctl dsd-mode` + a player that writes raw DSD as 32-bit words (see `docs/HARDWARE.md`).

## Building a patched snd-usb-audio for your running kernel

You need your kernel's headers/devel package and its sound/usb sources (same version):

```sh
# get the source of your kernel version, e.g. from kernel.org or your distro's source package
cd linux-<version>
patch -p1 < /path/to/SbAeX/kernel/0001-*.patch      # and/or 0002
make -C /lib/modules/$(uname -r)/build M=$PWD/sound/usb modules
sudo install -Dm644 sound/usb/snd-usb-audio.ko /lib/modules/$(uname -r)/updates/snd-usb-audio.ko
sudo depmod -a
# reboot, or stop the audio users and: sudo modprobe -r snd-usb-audio && sudo modprobe snd-usb-audio
```

With Secure Boot on, the module has to be signed with a key your system trusts. Remove the file
from `updates/` and run `depmod -a` to go back to the stock driver.
