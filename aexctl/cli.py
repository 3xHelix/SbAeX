"""aex-ctl command line."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from . import state as statefile
from .controls import (
    AEX, DSD_IFACE, DSD_MODES, DSD_PCM, DSD_RATE, FILTERS, HP_GAIN, HP_GAIN_CAPTURED, INPUT_PRESET,
    INPUT_SOURCE, MIC_JACK, REAR_JACK, CardState, PathState, hp_gain_db, hp_gain_raw,
    lineout_volume_raw, parse_filter,
)
from .mock import MockTransport
from .transport import DryRunTransport, RefusedRequest, TransportError

REAPPLY_NOTE = ("Note: Windows re-applies the filter and the path at every stream start, and the card "
                "forgets the path over S3. 'aex-ctl save' keeps a copy; 'aex-ctl restore' re-applies it.")
SHARED_INPUT_NOTE = ("Line-In and S/PDIF In share input interface 3 (EP 0x84): "
                     "only one of them can be recorded at a time.")

REAR_NAME = {"headphone": "Headphone", "lineout": "Line-Out (RCA)"}
SOURCE_NAME = {"spdif": "S/PDIF in (optical)", "line": "Line-In (analog)"}
MIC_NAME = {"mic": "Mic", "line": "line level"}
PRESET_NAME = {"mic": "mic (Nexus: Microphone)", "line-in": "line-in (Nexus: Line-In)"}


def describe_path(p: PathState) -> str:
    preset = PRESET_NAME.get(p.preset, "none (00 01: Windows' resume leaves this; no Nexus setting)")
    return (f"{p.raw.hex(' ')} = rear jack {REAR_NAME[p.rear_jack]}, input 3 {SOURCE_NAME[p.input_source]}, "
            f"mic jack {MIC_NAME[p.mic_jack]}; preset {preset}")


def describe_state(s: CardState) -> list[str]:
    f = FILTERS[s.filter] if s.filter is not None else None
    dsd = ", ".join(f"{o} {m}" for o, m in s.dsd.items()) or "none recorded"
    return [
        "path   : " + (describe_path(PathState(bytes(s.path))) if s.path is not None else "not saved"),
        "filter : " + (f"{f.value} {f.name}" if f is not None else "not saved"),
        "DSD    : " + dsd + "  (intent: the last mode set with 'aex-ctl dsd-mode'; the card has no read)",
    ]


def state_path(args) -> str:
    return args.state_file or statefile.default_state_path()


def open_transport(args, printer=print):
    """Real card, dry run with an offline model, or dry run with live reads."""
    if args.dry_run:
        live = None
        if args.live_reads:
            from .transport import PyUsbTransport
            live = PyUsbTransport()
        return DryRunTransport(MockTransport(), live=live, printer=printer)
    if args.live_reads:
        raise SystemExit("--live-reads only makes sense with --dry-run")
    from .transport import PyUsbTransport
    return PyUsbTransport()


def cmd_status(card: AEX, args, out) -> None:
    s = card.status()
    f = s["filter"]
    p = s["path"]
    out(f"Digital filter : {f.value} {f.name}" + ("" if f.captured else "  (value not yet captured)"))
    out(f"DAC mute bits  : {s['dac_mute_bits']} (ES9039 reg 0x56 bits[1:0]; 0 = not muted)")
    out(f"Rear jack      : {REAR_NAME[s['rear_jack']]}")
    out(f"Input 3 source : {SOURCE_NAME[s['input_source']]}  (Line-In or S/PDIF In, not both)")
    out(f"Mic jack mode  : {MIC_NAME[s['mic_jack']]}")
    out(f"Input preset   : {PRESET_NAME.get(s['input_preset'], 'none (bytes 1-2 = 00 01)')}")
    out(f"Path bytes     : {p.raw.hex(' ')} (6D/6C wIndex 6: rear jack, input 3 source, mic jack mode)")
    out("DSD mode       : unknown (the card has no known read for it; not queried)")
    out("Headphone gain : not stored on the card (a volume curve; see 'aex-ctl hp-gain --print')")


def cmd_filter(card: AEX, args, out) -> None:
    if args.value is None:
        f = card.get_filter()
        out(f"{f.value} {f.slug}  {f.name}")
    elif args.value == "list":
        for f in FILTERS:
            tag = "captured" if f.captured else "from the driver decode, not yet captured"
            out(f"{f.value} {f.slug:20s} {f.name}  [{tag}]")
    else:
        f = card.set_filter(parse_filter(args.value))
        out(f"Digital filter set: {f.value} {f.name}")
        out(REAPPLY_NOTE)


def cmd_rear_jack(card: AEX, args, out) -> None:
    if args.mode is None:
        out(card.get_rear_jack())
    else:
        card.set_rear_jack(args.mode)
        out(f"Rear jack set: {args.mode}")
        out(REAPPLY_NOTE)


def cmd_input_source(card: AEX, args, out) -> None:
    if args.source is None:
        out(card.get_input_source())
    else:
        p = card.set_input_source(args.source)
        out(f"Input 3 source set: {args.source} (path now {p.hex(' ')})")
        out(SHARED_INPUT_NOTE)
        out(REAPPLY_NOTE)


def cmd_mic_jack(card: AEX, args, out) -> None:
    if args.mode is None:
        out(card.get_mic_jack())
    else:
        p = card.set_mic_jack(args.mode)
        out(f"Mic jack mode set: {args.mode} (path now {p.hex(' ')})")
        out(REAPPLY_NOTE)


def cmd_input_preset(card: AEX, args, out) -> None:
    if args.preset is None:
        out(card.get_input_preset() or "none (path bytes 1-2 = 00 01)")
    else:
        p = card.set_input_preset(args.preset)
        out(f"Input preset set: {PRESET_NAME[args.preset]} (path now {p.hex(' ')})")
        out(SHARED_INPUT_NOTE)
        out(REAPPLY_NOTE)


def cmd_hp_gain(card: AEX | None, args, out) -> None:
    raw = hp_gain_raw(args.gain, args.base_db)
    tag = "" if HP_GAIN_CAPTURED[args.gain] else "  (Mid: driver decode only, not yet captured)"
    out(f"Headphone gain {args.gain} at base {args.base_db:g} dB -> FU30 volume "
        f"{raw / 256:.2f} dB (0x{raw & 0xffff:04x}){tag}")
    if args.print_only:
        return
    card.set_hp_gain(args.gain, args.base_db, check_jack=not args.no_jack_check)


def cmd_rear_volume(card: AEX | None, args, out) -> None:
    raw = lineout_volume_raw(args.db)
    out(f"Rear volume {args.db:g} dB in Line-Out mode -> FU30 volume {raw / 256:.2f} dB "
        f"(0x{raw & 0xffff:04x}) = dB x 256, no curve (c21)")
    if args.print_only:
        return
    card.set_lineout_volume(args.db, check_jack=not args.no_jack_check)


def cmd_dsd_mode(card: AEX, args, out) -> None:
    data = card.set_dsd_mode(args.output, args.mode)
    out(f"DSD mode {args.output} = {args.mode}: 40 6C 0000 0000 [{data.hex(' ')}]"
        + ("" if args.mode == "pcm" else "  (EXPERIMENTAL: values 1-3 are from the driver code, never captured)"))
    if args.mode != "pcm":
        out(f"Next: wait >= 50 ms, then play S32_LE stereo at {DSD_RATE[args.mode]} Hz on {DSD_PCM[args.output]}\n"
            f"  (interface {DSD_IFACE[args.output]} alt 3, 32-bit), 4 DSD bytes per sample, oldest byte in\n"
            "  bits 31..24, MSB-first bits, no DoP markers.\n"
            f"  When playback stops: aex-ctl dsd-mode {args.output} pcm")
    else:
        out("PCM mode is what Windows sends at every PCM stream open, DoP included. The card does not "
            "seem to decode DoP:\n  in the Line-In loop test (c08) DoP played as PCM noise, no music "
            "(pending an ear check).\n  Native mode (dsd64/128/256) is the only candidate DSD path.")
    if args.dry_run:
        return
    path = state_path(args)
    try:
        statefile.record_dsd(path, args.output, args.mode)
        out(f"DSD intent recorded in {path} ('aex-ctl restore' puts recorded outputs back to pcm)")
    except (OSError, statefile.StateFileError) as e:
        card.warnings.append(f"DSD intent not recorded: {e}")


def cmd_save(card: AEX, args, out) -> None:
    path = state_path(args)
    dsd = {}
    try:
        dsd = statefile.load(path).dsd
    except FileNotFoundError:
        pass
    except (OSError, statefile.StateFileError) as e:
        card.warnings.append(f"previous state file unusable ({e}); DSD intent not carried over")
    s = card.read_state(dsd)
    if args.dry_run:
        out(f"Would save to {path}:")
    else:
        statefile.save(path, s)
        out(f"Saved to {path}:")
    for line in describe_state(s):
        out("  " + line)
    if args.dry_run:
        out("(dry run: state file not written)")


def cmd_restore(card: AEX, args, out) -> None:
    s = args.loaded_state
    if s == CardState():
        out(f"{state_path(args)} holds nothing to restore.")
        return
    card.apply_state(s)
    out(f"Restored from {state_path(args)}:")
    for line in describe_state(s):
        out("  " + line)
    for output, mode in s.dsd.items():
        if mode != "pcm":
            out(f"  ({output}: recorded {mode}, restored as pcm; restore never re-enters native DSD)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="aex-ctl",
        description="Card-side controls for the Creative Sound Blaster AE-X (USB 041e:32b6).")
    p.add_argument("--version", action="version", version=f"aex-ctl {__version__}")
    p.add_argument("-n", "--dry-run", action="store_true",
                   help="send nothing; print the transfers. Reads are answered by an offline model "
                        "of the card's power-on state unless --live-reads is given")
    p.add_argument("--live-reads", action="store_true",
                   help="with --dry-run: do the read steps on the real card, print the writes only")
    p.add_argument("-v", "--verbose", action="store_true", help="print every transfer afterwards")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=text, description=text)

    add("status", "read filter, DAC mute and the path bytes (read-only)")

    s = add("filter", "get or set the DAC digital filter (0-7)")
    s.add_argument("value", nargs="?", help="'list', a number 0-7 or a name; omit to read")

    s = add("rear-jack", "rear 3.5 mm jack: headphone or lineout (RCA)")
    s.add_argument("mode", nargs="?", choices=list(REAR_JACK))

    s = add("input-source",
            "path byte1 alone: what input interface 3 (EP 0x84) records, spdif (optical in) or "
            "line (analog Line-In). Line-In and S/PDIF In share that one interface: only one at a time")
    s.add_argument("source", nargs="?", choices=list(INPUT_SOURCE))

    s = add("mic-jack",
            "path byte2 alone: rear mic jack at mic level (Microphone, interface 1) or line level")
    s.add_argument("mode", nargs="?", choices=list(MIC_JACK))

    s = add("input-preset",
            "Nexus' Microphone / Line-In switch, as Windows sends it: mic = bytes 1-2 00 00, "
            "line-in = 01 01, plus Windows' follow-ups. Line-In and S/PDIF In share one interface")
    s.add_argument("preset", nargs="?", choices=list(INPUT_PRESET))

    s = add("hp-gain", "Headphone Gain as Windows does it: a volume on FU30")
    s.add_argument("gain", choices=list(HP_GAIN))
    s.add_argument("--base-db", type=float, required=True,
                   help="the volume you would have at High gain, in dB (-100..0)")
    s.add_argument("--print", dest="print_only", action="store_true",
                   help="only print the target dB; send nothing")
    s.add_argument("--no-jack-check", action="store_true", help="skip the rear jack read")

    s = add("rear-volume",
            "rear output volume in Line-Out mode, as Windows sends it: FU30 = dB x 256, no curve "
            "(Headphone mode: use hp-gain)")
    s.add_argument("db", type=float, help="-127.5..0 dB in 0.5 dB steps")
    s.add_argument("--print", dest="print_only", action="store_true",
                   help="only print the FU30 value; send nothing")
    s.add_argument("--no-jack-check", action="store_true", help="skip the rear jack read")

    state_help = ("state file (default: $XDG_STATE_HOME/aex-ctl/state.json, "
                  "else ~/.local/state/aex-ctl/state.json)")

    s = add("dsd-mode",
            "EXPERIMENTAL native DSD mode per output (pcm, dsd64, dsd128, dsd256). Native DSD is the "
            "only candidate DSD path: the card did not decode DoP in the loop test (pending an ear "
            "check). Records the mode in the state file")
    s.add_argument("output", choices=["rear", "front", "coax"])
    s.add_argument("mode", choices=list(DSD_MODES))
    s.add_argument("--state-file", help=state_help)

    s = add("save",
            "store the path bytes and the filter (read from the card) and the recorded DSD intent "
            "in the state file")
    s.add_argument("--state-file", help=state_help)

    s = add("restore",
            "re-apply the state file: filter, path bytes (with the DAC muted around it, as Windows "
            "does), DSD intent. Use after resume or replug")
    s.add_argument("--state-file", help=state_help)
    s.add_argument("--if-saved", action="store_true",
                   help="do nothing (exit 0) when there is no state file or no card: for the "
                        "boot/plug-in and resume hooks, before anything was saved")
    return p


COMMANDS = {"status": cmd_status, "filter": cmd_filter, "rear-jack": cmd_rear_jack,
            "input-source": cmd_input_source, "mic-jack": cmd_mic_jack,
            "input-preset": cmd_input_preset, "hp-gain": cmd_hp_gain, "rear-volume": cmd_rear_volume,
            "dsd-mode": cmd_dsd_mode, "save": cmd_save, "restore": cmd_restore}


def main(argv=None, out=print, transport_factory=open_transport) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "filter" and args.value not in (None, "list"):
        try:
            parse_filter(args.value)   # refuse before opening anything
        except ValueError as e:
            out(f"aex-ctl: {e}")
            return 2
    if args.cmd == "hp-gain":
        try:
            hp_gain_db(args.gain, args.base_db)
        except ValueError as e:
            out(f"aex-ctl: {e}")
            return 2
    if args.cmd == "rear-volume":
        try:
            lineout_volume_raw(args.db)
        except ValueError as e:
            out(f"aex-ctl: {e}")
            return 2
    if args.cmd == "restore":
        try:
            args.loaded_state = statefile.load(state_path(args))
        except FileNotFoundError:
            if args.if_saved:
                return 0
            out(f"aex-ctl: no saved state at {state_path(args)}: run 'aex-ctl save' first")
            return 2
        except (OSError, statefile.StateFileError) as e:
            out(f"aex-ctl: {e}")
            return 2
    needs_card = not (args.cmd in ("hp-gain", "rear-volume") and args.print_only) and not (
        args.cmd == "filter" and args.value == "list")
    t = None
    try:
        t = transport_factory(args, printer=out) if needs_card else None
        card = AEX(t) if t is not None else None
        COMMANDS[args.cmd](card, args, out)
        if card is not None:
            for w in card.warnings:
                out(f"warning: {w}")
        if args.dry_run and needs_card:
            out("(dry run: nothing above was written to the card)")
        if args.verbose and t is not None:
            for tr in t.log:
                out(f"  {tr}")
    except TransportError as e:
        if args.cmd == "restore" and getattr(args, "if_saved", False) and "not found" in str(e):
            return 0
        out(f"aex-ctl: {e}")
        return 1
    except (ValueError, RefusedRequest) as e:
        out(f"aex-ctl: {e}")
        return 1
    finally:
        if t is not None:
            t.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
