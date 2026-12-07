#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Install aex-ctl and the Sound Blaster AE-X desktop integration (Linux).
#
#   sudo ./install.sh              install (or update)
#   sudo ./install.sh --uninstall  remove what install.sh installed (keeps your saved settings)
#   sudo ./install.sh --purge      --uninstall, and delete /var/lib/aex-ctl (saved settings)
#   ./install.sh --dry-run         print what would be done
#
# What it installs:
#   /usr/local/lib/aex-ctl/aexctl/ + /usr/local/bin/aex-ctl      the tool (needs python3 + pyusb)
#   /usr/share/alsa-card-profile/mixer/profile-sets/creative-aex.conf   PipeWire profile set:
#   /usr/share/alsa-card-profile/mixer/paths/creative-aex-*.conf          rear = main output
#   /etc/udev/rules.d/89-aex-pipewire.rules     use that profile set for the AE-X
#   /etc/udev/rules.d/70-aex.rules              aex-ctl without root + restore at plug-in/boot
#   /etc/wireplumber/wireplumber.conf.d/51-aex-priority.conf   rear > front panel > S/PDIF
#     (WirePlumber 0.4: /etc/wireplumber/main.lua.d/51-aex-priority.lua)
#   /etc/systemd/system/aex-ctl-restore.service
#   /usr/lib/systemd/system-sleep/aex-ctl       restore after resume (the card forgets over S3)
#   /var/lib/aex-ctl/                           'sudo aex-ctl save' keeps the settings here
set -eu

SRC=$(cd "$(dirname "$0")" && pwd)
PREFIX=/usr/local
BINDIR=$PREFIX/bin
LIBDIR=$PREFIX/lib/aex-ctl
ACP=/usr/share/alsa-card-profile/mixer
STATEDIR=/var/lib/aex-ctl
MANIFEST=$STATEDIR/installed-files
MODE=install DRY=0
for a in "$@"; do
	case "$a" in
	--uninstall) MODE=uninstall ;;
	--purge) MODE=purge ;;
	--dry-run|-n) DRY=1 ;;
	-h|--help) sed -n '3,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
	*) echo "unknown option: $a" >&2; exit 2 ;;
	esac
done

run() { if [ "$DRY" = 1 ]; then echo "  $*"; else "$@"; fi; }
if [ "$DRY" = 0 ] && [ "$(id -u)" != 0 ]; then
	echo "run as root (sudo $0 $*), or --dry-run" >&2
	exit 1
fi

reload() {
	run udevadm control --reload
	run systemctl daemon-reload
	run udevadm trigger --subsystem-match=sound --action=change
	# uaccess on the card's USB node now (no re-login); "change" doesn't start the restore
	run udevadm trigger --subsystem-match=usb --attr-match=idVendor=041e --attr-match=idProduct=32b6 --action=change
	echo "Restart the desktop's audio to pick up the profile (as your user, not root):"
	echo "  systemctl --user restart wireplumber pipewire pipewire-pulse"
}

if [ "$MODE" != install ]; then
	if [ -f "$MANIFEST" ]; then
		while IFS= read -r f; do
			case "$f" in /*) [ -e "$f" ] && run rm -f -- "$f" ;; esac
		done < "$MANIFEST"
		run rm -rf -- "$LIBDIR"
		run rm -f -- "$MANIFEST"
	else
		echo "no $MANIFEST: nothing installed by this script"
	fi
	if [ "$MODE" = purge ]; then
		run rm -rf -- "$STATEDIR"
	fi
	reload
	echo "aex-ctl removed${MODE:+ ($MODE)}."
	exit 0
fi

# install
if ! python3 -c 'import usb.core' 2>/dev/null; then
	echo "python3 + pyusb are needed first:" >&2
	echo "  Fedora: sudo dnf install python3-pyusb   Debian/Ubuntu: sudo apt install python3-usb" >&2
	echo "  Arch: sudo pacman -S python-pyusb" >&2
	[ "$DRY" = 1 ] || exit 1
fi

INSTALLED=()
put() {	# put MODE SRC DEST [sed-bindir]
	run install -D -m "$1" "$2" "$3"
	if [ "${4:-}" = sub ]; then
		run sed -i "s|@BINDIR@|$BINDIR|g" "$3"
	fi
	INSTALLED+=("$3")
}

run mkdir -p "$LIBDIR" "$STATEDIR"
run chmod 755 "$STATEDIR"
run rm -rf -- "$LIBDIR/aexctl"
run cp -r "$SRC/aexctl" "$LIBDIR/aexctl"
run find "$LIBDIR" -name __pycache__ -prune -exec rm -rf {} +
if [ "$DRY" = 1 ]; then
	echo "  write $BINDIR/aex-ctl (python3 wrapper)"
else
	mkdir -p "$BINDIR"
	cat > "$BINDIR/aex-ctl" <<EOF
#!/bin/sh
# aex-ctl (installed by install.sh)
PYTHONPATH="$LIBDIR\${PYTHONPATH:+:\$PYTHONPATH}" exec python3 -m aexctl "\$@"
EOF
	chmod 755 "$BINDIR/aex-ctl"
fi
INSTALLED+=("$BINDIR/aex-ctl")

put 644 "$SRC/pipewire/creative-aex.conf" "$ACP/profile-sets/creative-aex.conf"
for p in rear front spdif; do
	put 644 "$SRC/pipewire/paths/creative-aex-$p.conf" "$ACP/paths/creative-aex-$p.conf"
done
put 644 "$SRC/udev/89-aex-pipewire.rules" /etc/udev/rules.d/89-aex-pipewire.rules
put 644 "$SRC/udev/70-aex.rules" /etc/udev/rules.d/70-aex.rules
# WirePlumber 0.5+ reads wireplumber.conf.d/*.conf; 0.4 (Debian 12, Ubuntu 24.04) reads main.lua.d/*.lua
WPVER=$(wireplumber --version 2>/dev/null | sed -n 's/.*libwireplumber \([0-9][0-9.]*\).*/\1/p' | head -1)
case "$WPVER" in
0.4*) put 644 "$SRC/wireplumber/51-aex-priority.lua" /etc/wireplumber/main.lua.d/51-aex-priority.lua ;;
*) put 644 "$SRC/wireplumber/51-aex-priority.conf" /etc/wireplumber/wireplumber.conf.d/51-aex-priority.conf ;;
esac
put 644 "$SRC/systemd/aex-ctl-restore.service" /etc/systemd/system/aex-ctl-restore.service sub
put 755 "$SRC/systemd/aex-ctl-sleep" /usr/lib/systemd/system-sleep/aex-ctl sub

if [ "$DRY" = 1 ]; then
	echo "  write $MANIFEST (${#INSTALLED[@]} files)"
else
	printf '%s\n' "${INSTALLED[@]}" > "$MANIFEST"
fi
reload
cat <<EOF
aex-ctl installed. Next:
  aex-ctl status                   what the card is set to
  aex-ctl rear-jack lineout        (or headphone), aex-ctl input-preset line-in, ...
  sudo aex-ctl save                keep these settings: restored at boot, plug-in and resume
EOF
