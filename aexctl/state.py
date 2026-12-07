"""The state file behind 'aex-ctl save' / 'aex-ctl restore'.

The AE-X forgets its path bytes over S3 (it reads 00 00 00 after resume: c14 on
Windows, and the same on Linux, 2026-12-07), so Linux keeps its own copy. (Windows
re-derives byte 1 from the rear mic jack's plug state instead: c11.) DSD mode has no read on the card: 'dsd-mode' records the last mode
set per output here (the "intent"), and 'save' carries it over.

JSON, every key optional (a missing key is left alone by 'restore'):
  {"format": 1, "path": "00 00 01", "filter": 0, "dsd": {"rear": "pcm"}}

Default location: $AEX_CTL_STATE if set; as root /var/lib/aex-ctl/state.json (the file the
boot/resume restore uses: 'sudo aex-ctl save'); else $XDG_STATE_HOME/aex-ctl/state.json,
else ~/.local/state/aex-ctl/state.json.
"""

from __future__ import annotations

import json
import os

from .controls import CardState, check_state

FORMAT = 1


class StateFileError(ValueError):
    """The state file exists but cannot be used."""


SYSTEM_STATE = "/var/lib/aex-ctl/state.json"


def default_state_path(env=None, euid=None) -> str:
    env = os.environ if env is None else env
    if env.get("AEX_CTL_STATE"):
        return env["AEX_CTL_STATE"]
    if (os.geteuid() if euid is None else euid) == 0:
        return SYSTEM_STATE
    base = env.get("XDG_STATE_HOME", "")
    if not os.path.isabs(base):   # the XDG spec says to ignore relative paths
        base = os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "aex-ctl", "state.json")


def to_json(s: CardState) -> dict:
    d: dict = {"format": FORMAT}
    if s.path is not None:
        d["path"] = bytes(s.path).hex(" ")
    if s.filter is not None:
        d["filter"] = s.filter
    if s.dsd:
        d["dsd"] = dict(s.dsd)
    return d


def from_json(d) -> CardState:
    if not isinstance(d, dict) or d.get("format") != FORMAT:
        raise StateFileError(f"not an aex-ctl state (format {FORMAT}) file")
    path = d.get("path")
    if path is not None:
        if not isinstance(path, str):
            raise StateFileError("'path' must be a hex string like \"00 00 01\"")
        try:
            path = bytes.fromhex(path)
        except ValueError as e:
            raise StateFileError(f"'path': {e}") from e
    flt = d.get("filter")
    if flt is not None and (isinstance(flt, bool) or not isinstance(flt, int)):
        raise StateFileError("'filter' must be a number 0-7")
    dsd = d.get("dsd", {})
    if not isinstance(dsd, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in dsd.items()):
        raise StateFileError("'dsd' must map an output to a mode, e.g. {\"rear\": \"pcm\"}")
    s = CardState(path=path, filter=flt, dsd=dict(dsd))
    try:
        check_state(s)
    except ValueError as e:
        raise StateFileError(str(e)) from e
    return s


def load(path: str) -> CardState:
    """Raises FileNotFoundError if there is no file, StateFileError if it is unusable."""
    with open(path, encoding="utf-8") as f:
        try:
            d = json.load(f)
        except ValueError as e:
            raise StateFileError(f"{path}: not JSON ({e})") from e
    try:
        return from_json(d)
    except StateFileError as e:
        raise StateFileError(f"{path}: {e}") from e


def save(path: str, s: CardState) -> None:
    """Write atomically (temporary file + rename), creating the directory if needed."""
    check_state(s)
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(to_json(s), f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def record_dsd(path: str, output: str, mode: str) -> CardState:
    """Store the DSD mode intent for one output, keeping everything else in the file."""
    try:
        old = load(path)
    except FileNotFoundError:
        old = CardState()
    s = CardState(path=old.path, filter=old.filter, dsd={**old.dsd, output: mode})
    save(path, s)
    return s
