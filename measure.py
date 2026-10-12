#!/usr/bin/env python3
"""Read-only KWin measurements; only explicit capture writes local fit data."""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time


FITS_PATH = Path(__file__).resolve().parent / "fits.json"
UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


class MeasurementError(Exception):
    """An actionable CLI error, displayed without a traceback."""


def utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_uuid(value):
    text = str(value)
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1]
    return text.lower() if UUID_RE.fullmatch(text) else None


def rectangle(info):
    """Validate finite geometry, retaining negative/fractional/off-screen values."""
    result = {}
    for key in ("x", "y", "width", "height"):
        value = info.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise MeasurementError(f"Rectangle {key} must be a finite number")
        try:
            valid = math.isfinite(value)
        except OverflowError:
            valid = False
        if not valid or (key in ("width", "height") and value <= 0):
            raise MeasurementError(f"Rectangle {key} must be finite" +
                                   (" and positive" if key in ("width", "height") else ""))
        result[key] = int(value) if value == int(value) else float(value)
    result["right"] = result["x"] + result["width"]
    result["bottom"] = result["y"] + result["height"]
    try:
        bounds_finite = all(math.isfinite(result[k]) for k in ("right", "bottom"))
    except OverflowError:
        bounds_finite = False
    if not bounds_finite:
        raise MeasurementError("Rectangle exclusive bounds overflow")
    return result


def select_window(windows, selection):
    text = selection.strip().lower()
    full = canonical_uuid(text)
    if full:
        matches = [w for w in windows if w["uuid"] == full]
    else:
        if not re.fullmatch(r"[0-9a-f-]{8,35}", text):
            raise MeasurementError("Use a full UUID or a unique UUID prefix of at least 8 characters")
        matches = [w for w in windows if w["uuid"].startswith(text)]
    if not matches:
        raise MeasurementError(f"Unknown window {selection!r}; run list again (it may have closed)")
    if len(matches) != 1:
        raise MeasurementError(f"Ambiguous window prefix {selection!r}; use a full UUID")
    return matches[0]


class KWin:
    def __init__(self):
        try:
            import dbus  # Help, fits display and pure tests do not need D-Bus.
        except ImportError as exc:
            raise MeasurementError("Missing Python dbus module; use the system Python with python-dbus") from exc
        self.dbus = dbus
        try:
            bus = dbus.SessionBus()
            if not bus.name_has_owner("org.kde.KWin"):
                raise MeasurementError("No org.kde.KWin in this session; run inside the KDE Wayland session")
            self.runner = dbus.Interface(bus.get_object("org.kde.KWin", "/WindowsRunner"), "org.kde.krunner1")
            self.kwin = dbus.Interface(bus.get_object("org.kde.KWin", "/KWin"), "org.kde.KWin")
            self.properties = dbus.Interface(bus.get_object("org.kde.KWin", "/VirtualDesktopManager"),
                                             "org.freedesktop.DBus.Properties")
        except dbus.DBusException as exc:
            raise MeasurementError(f"Cannot connect to the KDE session bus: {exc}") from exc

    def call(self, method, *args):
        try:
            return method(*args, timeout=5)
        except self.dbus.DBusException as exc:
            raise MeasurementError(f"KWin read failed: {exc}") from exc

    def window(self, uuid):
        info = self.call(self.kwin.getWindowInfo, "{" + uuid + "}")
        if not info:  # KWin returns an empty map for a window that vanished.
            return None
        actual = canonical_uuid(info.get("uuid", ""))
        if actual != uuid:
            raise MeasurementError(f"KWin returned an unexpected window UUID for {uuid}")
        return {"uuid": uuid, "application": str(info.get("resourceClass", "")),
                "desktops": [str(d) for d in info.get("desktops", [])],
                "minimized": bool(info.get("minimized", False)),
                "fullscreen": bool(info.get("fullscreen", False)),
                **rectangle(info)}

    def snapshot(self):
        ids = set()
        for match in self.call(self.runner.Match, "windows"):
            entry = str(match[0])
            uuid = canonical_uuid(entry[2:]) if entry.startswith("0_") else None
            if uuid:
                ids.add(uuid)
        windows = [w for uuid in sorted(ids) if (w := self.window(uuid)) is not None]
        props = self.call(self.properties.GetAll, "org.kde.KWin.VirtualDesktopManager")
        desktops = [{"number": int(d[0]) + 1, "uuid": str(d[1]), "name": str(d[2])}
                    for d in props.get("desktops", [])]
        return {"windows": windows, "desktops": desktops,
                "current_desktop": str(props.get("current", ""))}


def validate_utc(value, label):
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.utcoffset() is None or timestamp.utcoffset().total_seconds() != 0:
            raise ValueError("not UTC")
    except (AttributeError, TypeError, ValueError) as exc:
        raise MeasurementError(f"Invalid {label} UTC timestamp") from exc


def validate_output_metadata(metadata):
    if not isinstance(metadata, dict):
        raise MeasurementError("Output metadata must be an object")
    source = metadata.get("source")
    if not isinstance(source, str) or not source.strip():
        raise MeasurementError("Output metadata requires a non-empty source string")
    validate_utc(metadata.get("measured_at"), "output metadata measured_at")
    outputs = metadata.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        raise MeasurementError("Output metadata requires a non-empty outputs list")
    active = 0
    for output in outputs:
        if not isinstance(output, dict) or not isinstance(output.get("name"), str) or not output["name"].strip():
            raise MeasurementError("Each output requires a non-empty name string")
        name = output["name"]
        if any(type(output.get(key)) is not bool for key in ("connected", "enabled")):
            raise MeasurementError(f"Output {name} requires boolean connected/enabled flags")
        if not (output["connected"] and output["enabled"]):
            continue  # Disabled/disconnected outputs need not have a usable geometry.
        active += 1
        pos, size = output.get("pos"), output.get("size")
        if not isinstance(pos, dict) or not isinstance(size, dict):
            raise MeasurementError(f"Output {name} requires pos and size objects")
        try:
            rectangle({"x": pos.get("x"), "y": pos.get("y"),
                       "width": size.get("width"), "height": size.get("height")})
        except MeasurementError as exc:
            raise MeasurementError(f"Output {name} geometry: {exc}") from exc
        scale = output.get("scale")
        try:
            valid_scale = (not isinstance(scale, bool) and isinstance(scale, (int, float))
                           and math.isfinite(scale) and scale > 0)
        except OverflowError:
            valid_scale = False
        if not valid_scale:
            raise MeasurementError(f"Output {name} scale must be a finite positive number")
    if not active:
        raise MeasurementError("Output metadata requires at least one enabled connected output")
    return metadata


def screen_metadata():
    """Keep reported fields, not a guessed logical size from resolution / scale."""
    try:
        completed = subprocess.run(["kscreen-doctor", "-j"], capture_output=True,
                                   text=True, timeout=5, check=True)
        data = json.loads(completed.stdout)
        if not isinstance(data, dict):
            raise MeasurementError("KScreen response must be an object")
        metadata = validate_output_metadata({"source": "kscreen-doctor -j", "measured_at": utc_now(),
                                             "outputs": data.get("outputs"), "screen": data.get("screen")})
        outputs = []
        for output in metadata["outputs"]:
            fields = ("id", "name", "connected", "enabled", "pos", "size", "scale",
                      "rotation", "currentModeId")
            item = {key: output[key] for key in fields if key in output}
            modes = output.get("modes")
            mode = next((m for m in modes if isinstance(m, dict) and "id" in m
                         and str(m["id"]) == str(output.get("currentModeId"))), None) \
                if isinstance(modes, list) else None
            item["current_mode"] = mode
            outputs.append(item)
        metadata["outputs"] = outputs
        return metadata
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, MeasurementError) as exc:
        raise MeasurementError(f"Cannot read live output metadata from kscreen-doctor -j: {exc}") from exc


def validate_fits(data):
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise MeasurementError("Fits file must be a version 1 JSON object")
    fits = data.get("fits")
    if not isinstance(fits, dict) or any(side not in ("left", "right") for side in fits):
        raise MeasurementError("Fits file must contain a fits object with left/right entries only")
    for side, fit in fits.items():
        if not isinstance(fit, dict) or not isinstance(fit.get("rectangle"), dict):
            raise MeasurementError(f"Invalid {side} fit rectangle")
        rect = rectangle(fit["rectangle"])
        if any(isinstance(fit["rectangle"].get(k), bool) or
               fit["rectangle"].get(k) != rect[k] for k in rect):
            raise MeasurementError(f"Invalid {side} fit: inconsistent or missing exclusive bounds")
        if not canonical_uuid(fit.get("uuid", "")) or not isinstance(fit.get("application"), str):
            raise MeasurementError(f"Invalid {side} fit UUID/application")
        if not isinstance(fit.get("desktops"), list) or not all(isinstance(d, str) for d in fit["desktops"]):
            raise MeasurementError(f"Invalid {side} fit desktops")
        validate_utc(fit.get("captured_at"), f"{side} fit")
        if "note" in fit and not isinstance(fit["note"], str):
            raise MeasurementError(f"Invalid {side} fit note: must be a string")
        try:
            validate_output_metadata(fit.get("output_metadata"))
        except MeasurementError as exc:
            raise MeasurementError(f"Invalid {side} fit output metadata: {exc}") from exc
    return data


def load_fits(path=FITS_PATH):
    try:
        if path.is_symlink():
            raise MeasurementError(f"Refusing symlink fits file: {path}")
        if not path.exists():
            return {"version": 1, "fits": {}}
        if not stat.S_ISREG(path.stat().st_mode):
            raise MeasurementError(f"Fits path is not a regular file: {path}")

        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError(f"Duplicate JSON key: {key}")
                result[key] = value
            return result

        def reject_constant(value):
            raise ValueError(f"Non-finite JSON value: {value}")

        def finite_float(value):
            number = float(value)
            if not math.isfinite(number):
                reject_constant(value)
            return number

        return validate_fits(json.loads(path.read_text(encoding="utf-8"),
                                        object_pairs_hook=unique_object, parse_constant=reject_constant,
                                        parse_float=finite_float))
    except (OSError, ValueError, MeasurementError) as exc:
        raise MeasurementError(f"Cannot read {path}; file left untouched: {exc}") from exc


def save_fit(side, fit, path=FITS_PATH):
    """Serialize helper writers and atomically replace valid data with a 0600 file."""
    if side not in ("left", "right"):
        raise MeasurementError("Fit side must be left or right")
    temporary = None
    try:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            data = load_fits(path)
            data["fits"][side] = fit
            validate_fits(data)
            payload = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
            fd, temporary = tempfile.mkstemp(prefix=".fits-", suffix=".tmp", dir=path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            temporary = None
            os.fsync(directory)
        finally:
            os.close(directory)
    except (OSError, ValueError) as exc:
        raise MeasurementError(f"Cannot save {path}: {exc}") from exc
    finally:
        if temporary is not None:
            os.unlink(temporary)


def desktop_label(window, snapshot):
    numbers = {d["uuid"]: str(d["number"]) for d in snapshot["desktops"]}
    return ",".join(numbers.get(d, d) for d in window["desktops"]) or "all"


def printable(value):
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(value))


def print_windows(windows, snapshot):
    columns = ("CLASS", "DESKTOP", "UUID", "X", "Y", "WIDTH", "HEIGHT", "RIGHT", "BOTTOM", "STATE")
    rows = []
    for w in windows:
        state = ",".join(k for k in ("minimized", "fullscreen") if w[k]) or "normal"
        rows.append([w["application"] or "-", desktop_label(w, snapshot), w["uuid"],
                     *(w[k] for k in ("x", "y", "width", "height", "right", "bottom")), state])
    rows = [[printable(cell) for cell in row] for row in [columns, *rows]]
    widths = [max(len(row[i]) for row in rows) for i in range(len(columns))]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    if len(rows) == 1:
        print("(no windows)")


def watch(client, duration, interval, as_json):
    print("Polling KWin geometry; unchanged geometry does NOT detect physical flashing. "
          "Events between polls may be missed.", file=sys.stderr, flush=True)
    deadline = time.monotonic() + duration
    previous = None
    polls = changes = 0
    while time.monotonic() < deadline:
        snapshot = client.snapshot()
        current = {w["uuid"]: w for w in snapshot["windows"]}
        events = []
        for uuid in sorted(current.keys() | (previous or {}).keys()):
            before, after = (previous or {}).get(uuid), current.get(uuid)
            if before == after:
                continue
            kind = "initial" if previous is None else ("appeared" if before is None else
                   "disappeared" if after is None else "changed")
            events.append({"time": utc_now(), "event": kind, "window": after or before,
                           "previous": before})
        for event in events:
            if as_json:
                print(json.dumps(event, allow_nan=False), flush=True)
            else:
                print(f"{event['time']} {event['event']}")
                if event["event"] == "changed":
                    print("  Previous rectangle:", rectangle(event["previous"]))
                print_windows([event["window"]], snapshot)
                sys.stdout.flush()
        if previous is not None:
            changes += len(events)
        previous = current
        polls += 1
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(interval, remaining))
    print(f"Watch complete: {polls} polls, {changes} changes after the initial snapshot.", file=sys.stderr)


def bounded_seconds(value, minimum, maximum=None):
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number of seconds") from exc
    if not math.isfinite(number) or number < minimum or (maximum is not None and number > maximum):
        limit = f" to {maximum}" if maximum is not None else " or greater"
        raise argparse.ArgumentTypeError(f"must be finite and {minimum}{limit} seconds")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="list live windows, without captions/titles")
    listing.add_argument("--json", action="store_true")
    watching = commands.add_parser("watch", help="bounded polling; cannot detect physical flashing")
    watching.add_argument("--duration", type=lambda v: bounded_seconds(v, 0.2, 300), default=20,
                          help="seconds, 0.2–300 (default: 20)")
    watching.add_argument("--interval", type=lambda v: bounded_seconds(v, 0.2), default=0.5,
                          help="seconds, at least 0.2 (default: 0.5)")
    watching.add_argument("--json", action="store_true", help="JSON Lines events; status on stderr")
    capture = commands.add_parser("capture", help="save a selected measurement, not a safety claim")
    capture.add_argument("side", choices=("left", "right"))
    capture.add_argument("--window", required=True, help="full UUID or unique prefix (at least 8 characters)")
    capture.add_argument("--note", help="optional personal visual assessment")
    commands.add_parser("fits", help="display saved JSON without contacting KWin")
    args = parser.parse_args(argv)
    try:
        if args.command == "fits":
            print(json.dumps(load_fits(), indent=2, ensure_ascii=False, allow_nan=False))
            return 0
        client = KWin()
        if args.command == "watch":
            watch(client, args.duration, args.interval, args.json)
            return 0
        snapshot = client.snapshot()
        if args.command == "list":
            if args.json:
                print(json.dumps(snapshot, indent=2, ensure_ascii=False, allow_nan=False))
            else:
                print_windows(snapshot["windows"], snapshot)
                for d in snapshot["desktops"]:
                    marker = " (current)" if d["uuid"] == snapshot["current_desktop"] else ""
                    print(printable(f"Desktop {d['number']}: {d['name']} [{d['uuid']}]{marker}"))
                print("Logical KWin coordinates; right/bottom are exclusive. Desktop all = all desktops.")
            return 0
        selected = select_window(snapshot["windows"], args.window)
        # Collect output metadata, then re-read the explicit window to avoid a stale selection.
        metadata = screen_metadata()
        window = client.window(selected["uuid"])
        if window is None:
            raise MeasurementError("Selected window vanished before capture; run list again")
        fit = {"captured_at": utc_now(), "uuid": window["uuid"],
               "application": window["application"], "desktops": window["desktops"],
               "rectangle": rectangle(window), "minimized": window["minimized"],
               "fullscreen": window["fullscreen"], "output_metadata": metadata}
        if args.note is not None:
            fit["note"] = args.note
        save_fit(args.side, fit)
        print(f"Saved {args.side} measurement for {window['uuid']} to {FITS_PATH}")
        print("This records geometry only. Visually confirm the usable patch and any flashing yourself.")
        return 0
    except (MeasurementError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
