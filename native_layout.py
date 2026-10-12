#!/usr/bin/env python3
"""One-shot, portable KWin custom layouts: apply, read-only status, scoped restore."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import measure

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / "profiles/damaged-1080p.json"
PLUGINS = ("screen-fit-right", "krohnkite")
Error = measure.MeasurementError


class ScriptFailure(Error):
    """Keep the one-shot's structured mutation proof through scoped cleanup."""
    def __init__(self, report):
        self.report = report
        super().__init__(f"One-shot script: {report.get('error')}; "
                         f"mutation started: {report.get('mutated', 'unknown')}")


def command(args):
    try:
        return subprocess.run([str(a) for a in args], check=True, capture_output=True,
                              text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise Error(f"{args[0]} failed: {getattr(exc, 'stderr', None) or exc}") from exc


def read_json(path):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError(f"Invalid JSON number: {value}")

    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=pairs,
                          parse_constant=invalid)
    except (OSError, ValueError) as exc:
        raise Error(f"Cannot read {path}: {exc}") from exc


def number(value, minimum=0, maximum=None):
    try:
        return (type(value) in (int, float) and math.isfinite(value) and value >= minimum
                and (maximum is None or value <= maximum))
    except OverflowError:
        return False


def validate_tree(tree, depth=0):
    if (not isinstance(tree, dict) or depth > 30 or
            set(tree) != {"geometry", "direction", "padding", "minimumSize", "children"}):
        raise Error("Invalid/deep tile tree")
    geometry = tree.get("geometry")
    if not isinstance(geometry, dict) or set(geometry) != {"x", "y", "width", "height"}:
        raise Error("Tile requires normalized geometry")
    if (not all(number(v, 0, 1) for v in geometry.values()) or
            geometry["width"] <= 0 or geometry["height"] <= 0 or
            geometry["x"] + geometry["width"] > 1 + 1e-8 or
            geometry["y"] + geometry["height"] > 1 + 1e-8):
        raise Error("Tile geometry is outside normalized output bounds")
    minimum = tree.get("minimumSize", {})
    if (not isinstance(minimum, dict) or set(minimum) != {"width", "height"} or
            not all(number(v, 0, 1) for v in minimum.values()) or
            geometry["width"] + 1e-8 < minimum["width"] or
            geometry["height"] + 1e-8 < minimum["height"]):
        raise Error("Tile cannot satisfy native minimumSize")
    if (type(tree.get("direction")) is not int or tree["direction"] not in (0, 1, 2) or
            not number(tree.get("padding")) or not isinstance(tree.get("children"), list)):
        raise Error("Invalid tile direction/padding/children")
    for child in tree["children"]:
        validate_tree(child, depth + 1)
        g = child["geometry"]
        if any(g[k] < geometry[k] - 1e-8 for k in ("x", "y")) or any(
                g[k] + g[size] > geometry[k] + geometry[size] + 1e-8
                for k, size in (("x", "width"), ("y", "height"))):
            raise Error("Child geometry must lie inside its parent")
    return tree


def load_profile(path=PROFILE):
    data = read_json(path)
    if not isinstance(data, dict) or set(data) != {"schema", "reference", "padding", "layoutDirection", "tiles"}:
        raise Error("Profile must contain only schema/reference/padding/layoutDirection/tiles")
    reference = data["reference"]
    if (type(data["schema"]) is not int or data["schema"] != 1 or
            not isinstance(reference, dict) or set(reference) != {"width", "height", "scale", "transform"} or
            any(not number(reference.get(k), 1) for k in ("width", "height")) or
            not number(reference.get("scale"), 0.01) or reference.get("transform") != "normal" or
            not number(data["padding"]) or data["layoutDirection"] != "floating" or
            not isinstance(data["tiles"], list) or len(data["tiles"]) != 2):
        raise Error("Profile requires schema 1, normal reference, and two floating tiles")
    profile_tree(data, {"width": 0, "height": 0})
    a, b = data["tiles"]
    if (min(a["x"] + a["width"], b["x"] + b["width"]) > max(a["x"], b["x"]) and
            min(a["y"] + a["height"], b["y"] + b["height"]) > max(a["y"], b["y"])):
        raise Error("Profile tiles overlap")
    return data


def profile_tree(profile, minimum):
    def node(g, children):
        return {"geometry": dict(g), "direction": 0, "padding": profile["padding"],
                "minimumSize": dict(minimum), "children": children}
    return validate_tree(node({"x": 0, "y": 0, "width": 1, "height": 1},
                              [node(g, []) for g in profile["tiles"]]))


def select_output(metadata, selector=None):
    measure.validate_output_metadata(metadata)
    active = [o for o in metadata["outputs"] if o["connected"] and o["enabled"]]
    matches = [o for o in active if o["name"] == selector] if selector else active
    if len(matches) != 1:
        names = ", ".join(o["name"] for o in active) or "none"
        raise Error(f"Select one active output with --output CONNECTOR; active outputs: {names}")
    return matches[0]


def check_output(output, profile):
    reference = profile["reference"]
    # KScreen size is checked against the actual logical KWin geometry too.
    if (output["size"] != {"width": reference["width"], "height": reference["height"]} or
            output["scale"] != reference["scale"] or
            type(output.get("rotation")) is not int or output["rotation"] != 1):
        raise Error(f"{output['name']} does not match profile logical {reference['width']}x"
                    f"{reference['height']}, scale {reference['scale']}, normal transform. "
                    "Recalibrate and edit the profile; physical damage is not silently scaled.")


def same(a, b):
    if type(a) in (int, float) and type(b) in (int, float):
        return abs(a - b) < 1e-8
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def native_json(tree, parent_direction=None):
    """Match TileManager::tileToJSon, not the richer recovery snapshot."""
    data = {}
    if parent_direction is not None:
        keys = ("width",) if parent_direction == 1 else (("height",) if parent_direction == 2
                                                       else ("x", "y", "width", "height"))
        data.update((k, tree["geometry"][k]) for k in keys)
    if parent_direction is None or tree["children"]:
        data["layoutDirection"] = ("floating", "horizontal", "vertical")[tree["direction"]]
        data["tiles"] = [native_json(t, tree["direction"]) for t in tree["children"]]
    return data


def render(request):
    source = (ROOT / "kwin/native-layout.js").read_text(encoding="utf-8")
    marker = "/* SCREEN_FIT_NATIVE_REQUEST */ null"
    if source.count(marker) != 1:
        raise Error("Native script request marker is missing/ambiguous")
    return source.replace(marker, json.dumps(request, allow_nan=False, separators=(",", ":")))


def installed_plugin(plugin):
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    roots = [data_home, *[Path(p) for p in os.environ.get(
        "XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")]]
    for root in roots:
        package = root / "kwin/scripts" / plugin
        if not (package / "metadata.json").is_file():
            continue
        metadata = read_json(package / "metadata.json")
        api, main = metadata.get("X-Plasma-API"), metadata.get("X-Plasma-MainScript")
        if (api not in ("javascript", "declarativescript") or not isinstance(main, str) or
                Path(main).is_absolute() or ".." in Path(main).parts or
                metadata.get("KPlugin", {}).get("Id") != plugin):
            raise Error(f"Unsupported installed script metadata: {plugin}")
        path = package / "contents" / main
        if not path.is_file():
            raise Error(f"Installed {plugin} entry point is missing: {path}")
        return path, api
    raise Error(f"Cannot restore {plugin}: installed script package is missing")


class Session:
    """Transient Python D-Bus reporter, unique script, specific ScriptN.run."""
    def __init__(self):
        try:
            import dbus
            import dbus.service
            from dbus.mainloop.glib import DBusGMainLoop
            from gi.repository import GLib
        except ImportError as exc:
            raise Error("Missing python-dbus or PyGObject/GLib; use distro system Python (see README)") from exc
        self.dbus, self.GLib = dbus, GLib
        DBusGMainLoop(set_as_default=True)
        try:
            self.bus = dbus.SessionBus()
            if not self.bus.name_has_owner("org.kde.KWin"):
                raise Error("No org.kde.KWin; run inside the KDE Wayland session")
            self.scripting = self.interface("/Scripting", "org.kde.kwin.Scripting")
            self.kwin = self.interface("/KWin", "org.kde.KWin")
        except dbus.DBusException as exc:
            raise Error(f"Cannot connect to KWin: {exc}") from exc

    def interface(self, path, name):
        try:
            return self.dbus.Interface(self.bus.get_object("org.kde.KWin", path), name)
        except self.dbus.DBusException as exc:
            raise Error(f"Cannot acquire KWin interface {path}: {exc}") from exc

    def call(self, method, *args, **kwargs):
        try:
            return method(*args, timeout=5, **kwargs)
        except self.dbus.DBusException as exc:
            raise Error(f"KWin D-Bus call failed: {exc}") from exc

    def version(self):
        info = str(self.call(self.kwin.supportInformation))
        match = re.search(r"^KWin version:\s*(\S+)", info, re.MULTILINE)
        if not match or "Operation Mode: Wayland" not in info:
            raise Error("Requires a KDE Wayland session with a readable KWin version")
        version = match[1]
        numeric = re.match(r"^(\d+)\.(\d+)(?:\.|$)", version)
        if not numeric or int(numeric[1]) != 6 or int(numeric[2]) < 6:
            raise Error(f"KWin {version} unsupported; baseline is Plasma/KWin 6.6+ (6.x)")
        return version

    def loaded(self, plugin):
        return bool(self.call(self.scripting.isScriptLoaded, plugin))

    def unload(self, plugin):
        if self.loaded(plugin):
            if not self.call(self.scripting.unloadScript, plugin) or self.loaded(plugin):
                raise Error(f"Could not unload specific script {plugin}")

    def start_plugin(self, plugin, path, api="javascript"):
        loader = self.scripting.loadDeclarativeScript if api == "declarativescript" else self.scripting.loadScript
        script_id = int(self.call(loader, str(path), plugin, signature="ss"))
        if script_id < 0:
            raise Error(f"KWin refused script {plugin}")
        self.call(self.interface(f"/Scripting/Script{script_id}", "org.kde.kwin.Script").run)

    @contextmanager
    def script(self, request):
        dbus, GLib = self.dbus, self.GLib
        plugin = "screen-fit-native-" + uuid.uuid4().hex
        reporter_name = "org.screenfit.NativeLayout.r" + uuid.uuid4().hex
        loop, result = GLib.MainLoop(), []
        try:
            kwin_owner = str(self.bus.get_name_owner("org.kde.KWin"))
        except dbus.DBusException as exc:
            raise Error(f"Cannot identify KWin reporter sender: {exc}") from exc

        class Reporter(dbus.service.Object):
            @dbus.service.method("org.screenfit.NativeLayout", in_signature="s", out_signature="",
                                 sender_keyword="sender")
            def Report(self, payload, sender=None):
                if str(sender) == kwin_owner and not result:
                    try:
                        result.append(json.loads(str(payload)))
                    except ValueError:
                        result.append({"ok": False, "error": "Malformed KWin report"})
                    loop.quit()

        try:
            name = dbus.service.BusName(reporter_name, bus=self.bus, do_not_queue=True)
            reporter = Reporter(name, "/ScreenFit")
        except dbus.DBusException as exc:
            raise Error(f"Cannot create transient D-Bus reporter: {exc}") from exc
        timer = None
        try:
            with tempfile.TemporaryDirectory(prefix="screen-fit-native-") as temporary:
                path = Path(temporary) / "main.js"
                path.write_text(render({**request, "reporter": reporter_name}), encoding="utf-8")
                self.start_plugin(plugin, path)

                def expired():
                    result.append({"ok": False, "error": "Timed out waiting for structured KWin report"})
                    loop.quit()
                    return False

                timer = GLib.timeout_add(8000, expired)
                if not result:
                    loop.run()
                if not result[0].get("ok"):
                    raise ScriptFailure(result[0])
                yield result[0]  # Caller waits for native autosave before scoped unload.
        finally:
            if timer is not None and GLib.MainContext.default().find_source_by_id(timer):
                GLib.source_remove(timer)
            try:
                self.unload(plugin)
            finally:
                reporter.remove_from_connection()
                try:
                    self.bus.release_name(reporter_name)
                except dbus.DBusException as exc:
                    raise Error(f"Cannot release transient reporter: {exc}") from exc


class Manager:
    def __init__(self, session_factory=Session, run=command, screen=measure.screen_metadata,
                 config_root=None, state_root=None, sleep=time.sleep):
        config_root = Path(config_root or os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        state_root = Path(state_root or os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        if not config_root.is_absolute() or not state_root.is_absolute():
            raise Error("XDG_CONFIG_HOME and XDG_STATE_HOME must be absolute")
        self.config_root, self.directory = config_root, state_root / "screen-fit"
        self.kwinrc = config_root / "kwinrc"
        self.state_path = self.directory / "native-backup.json"
        self.session_factory, self.run, self.screen, self.sleep = session_factory, run, screen, sleep

    def read_key(self, groups, key, default="__SCREEN_FIT_ABSENT__"):
        return self.run(["kreadconfig6", "--file", self.kwinrc,
                         *[a for g in groups for a in ("--group", g)], "--key", key, "--default", default])

    def plugin_keys(self):
        return {p: self.read_key(["Plugins"], p + "Enabled") for p in PLUGINS}

    def write_plugin(self, plugin, value):
        args = ["kwriteconfig6", "--file", self.kwinrc, "--group", "Plugins", "--key", plugin + "Enabled"]
        if value == "__SCREEN_FIT_ABSENT__":
            options = ["--delete"]
        else:
            options = ["--type", "bool", value] if value in ("true", "false") else [value]
        self.run(args + options)
        if self.read_key(["Plugins"], plugin + "Enabled") != value:
            raise Error(f"Plugin key {plugin} did not retain requested value (possibly immutable)")

    def output_uuid(self, output):
        # UUID is NOT an exposed scripting property. Read the current local KWin
        # output registry by connector, solely to verify its autosaved group.
        data = read_json(self.config_root / "kwinoutputconfig.json")
        if not isinstance(data, list):
            raise Error("Unsupported kwinoutputconfig.json format")
        entries = [entry for section in data if isinstance(section, dict) and section.get("name") == "outputs"
                   for entry in section.get("data", []) if isinstance(entry, dict) and
                   entry.get("connectorName") == output["name"]]
        if len(entries) != 1 or not measure.canonical_uuid(entries[0].get("uuid", "")):
            raise Error(f"Cannot uniquely resolve live connector {output['name']} in kwinoutputconfig.json; "
                        "open KDE Display Configuration and save, then retry")
        return measure.canonical_uuid(entries[0]["uuid"])

    def request(self, output, operation="snapshot", **extra):
        return {"operation": operation, "output": output["name"], "scale": output["scale"],
                "geometry": {**output["pos"], **output["size"]}, **extra}

    def snapshot(self, session, output, require_full_area=False):
        with session.script(self.request(output, requireFullArea=require_full_area)) as response:
            layouts = response["layouts"]
            ids = [entry["desktop"] for entry in layouts]
            if not ids or len(set(ids)) != len(ids) or any(not measure.canonical_uuid(i) for i in ids):
                raise Error("KWin returned missing/invalid/duplicate desktop IDs")
            for entry in layouts:
                validate_tree(entry["tree"])
            return layouts

    def state(self):
        if not self.state_path.exists():
            return None
        data = read_json(self.state_path)
        if (not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1 or
                not isinstance(data.get("outputs"), dict) or
                not isinstance(data.get("plugins"), dict) or set(data["plugins"]) != set(PLUGINS) or
                not all(isinstance(v, str) for v in data["plugins"].values()) or
                not isinstance(data.get("runtime"), dict) or set(data["runtime"]) != set(PLUGINS) or
                not all(type(v) is bool for v in data["runtime"].values())):
            raise Error("Unsupported native backup state")
        for record in data["outputs"].values():
            if not isinstance(record, dict) or not measure.canonical_uuid(record.get("uuid", "")):
                raise Error("Invalid output identity in native backup")
            for field in ("original", "expected"):
                if not isinstance(record.get(field), list):
                    raise Error("Invalid saved layout list")
                ids = [entry.get("desktop") for entry in record[field] if isinstance(entry, dict)]
                if (len(ids) != len(record[field]) or len(set(ids)) != len(ids) or
                        any(not measure.canonical_uuid(i) for i in ids)):
                    raise Error("Invalid saved desktop IDs")
                for entry in record[field]:
                    validate_tree(entry["tree"])
        return data

    @contextmanager
    def lock(self):
        if self.directory.is_symlink() or self.state_path.is_symlink() or self.kwinrc.is_symlink():
            raise Error("Refusing redirected native state/kwinrc")
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        # Lock the directory, with no persistent helper process or lock file.
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        except BlockingIOError as exc:
            raise Error("Another native_layout command is changing state") from exc
        finally:
            os.close(fd)

    def save(self, data):
        fd, path = tempfile.mkstemp(prefix=".native-", suffix=".tmp", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(data, indent=2, allow_nan=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(path, self.state_path)
            directory = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def recovery_copy(self):
        if not self.kwinrc.exists():
            return None
        fd, path = tempfile.mkstemp(prefix="kwinrc-", suffix=".bak", dir=self.directory)
        with os.fdopen(fd, "wb") as destination, self.kwinrc.open("rb") as source:
            shutil.copyfileobj(source, destination)
            destination.flush()
            os.fsync(destination.fileno())
        return str(path)

    def persisted(self, output_id, targets):
        results = []
        for entry in targets:
            groups = ["Tiling", entry["desktop"], output_id]
            tiles, padding = self.read_key(groups, "tiles"), self.read_key(groups, "padding")
            try:
                matches = same(json.loads(tiles), native_json(entry["tree"])) and same(
                    float(padding), entry["tree"]["padding"])
            except (ValueError, TypeError):
                matches = False
            results.append({"desktop": entry["desktop"], "matches": matches})
        return results

    def claim_progress(self, state, record, before, targets, report):
        """Accept only immediate per-desktop proof from our own write operation."""
        progress = report.get("progress", [])
        if not progress:
            return  # Preflight rejection/timeout does not authorize a new claim.
        if report.get("mutated") is not True or report.get("stage") != "mutation":
            raise Error("Mutation progress has no ownership proof")
        previous = {e["desktop"]: e["tree"] for e in before}
        desired = {e["desktop"]: e["tree"] for e in targets}
        claimed = {e["desktop"]: e["tree"] for e in record["expected"]}
        seen = set()
        for entry in progress:
            desktop = entry["desktop"]
            if (desktop in seen or desktop not in desired or
                    not same(entry.get("before"), previous.get(desktop))):
                raise Error("Mutation progress does not match scoped preflight")
            seen.add(desktop)
            tree = validate_tree(entry["tree"])
            if entry.get("outcome") == "complete":
                if not same(tree, desired[desktop]):
                    raise Error("Completed mutation proof does not match target")
            elif entry.get("outcome") == "partial":
                if report.get("ok") is not False or same(tree, previous[desktop]):
                    raise Error("Partial mutation has no changed-tree proof")
            else:
                raise Error("Unknown mutation progress outcome")
            claimed[desktop] = tree
        record["expected"] = [{"desktop": desktop, "tree": tree} for desktop, tree in claimed.items()]
        self.save(state)

    def write(self, session, output, output_id, before, targets, require_full_area=False, claim=None):
        try:
            return self.write_verified(session, output, output_id, before, targets, require_full_area, claim)
        except ScriptFailure as exc:
            if claim is not None:
                claim(exc.report)
            raise

    def write_verified(self, session, output, output_id, before, targets, require_full_area, claim):
        for entry in targets:
            validate_tree(entry["tree"])
        with session.script(self.request(output, "write", before=before, targets=targets,
                                         requireFullArea=require_full_area)) as response:
            if claim is not None:
                claim(response)  # Save proof before waiting for autosave or later edits.
            actual = {entry["desktop"]: entry["tree"] for entry in response["layouts"]}
            if not all(same(actual.get(e["desktop"]), e["tree"]) for e in targets):
                raise Error("Native response does not match targets")
            # Allow native debounce, then bounded reads of saved config. Never
            # write [Tiling] ourselves or reconfigure cached native layouts.
            self.sleep(2.2)
            for attempt in range(6):
                saved = self.persisted(output_id, targets)
                if all(item["matches"] for item in saved):
                    return response
                if attempt < 5:
                    self.sleep(0.5)
            raise Error("KWin native save could not be verified; backup retained; run status/restore")

    def preflight(self, selector, profile, mutation=False):
        for tool in ("kscreen-doctor", "kreadconfig6", *(("kwriteconfig6",) if mutation else ())):
            if shutil.which(tool) is None:
                raise Error(f"Missing {tool}; install distro dependency (see README), then retry")
        output = select_output(self.screen(), selector)
        if profile is not None:
            check_output(output, profile)
        session = self.session_factory()
        version = session.version()
        output_id = self.output_uuid(output)
        layouts = self.snapshot(session, output, require_full_area=profile is not None)
        return session, version, output, output_id, layouts

    def status(self, selector=None, profile_path=PROFILE):
        profile = load_profile(profile_path)
        session, version, output, output_id, layouts = self.preflight(selector, None)
        try:
            check_output(output, profile)
            profile_matches = all(same(entry["tree"], profile_tree(profile, entry["tree"]["minimumSize"]))
                                  for entry in layouts)
            profile_error = None
        except Error as exc:
            profile_matches, profile_error = False, str(exc)
        return {"kwinVersion": version, "output": output, "layouts": layouts,
                "profileMatches": profile_matches, "profileError": profile_error,
                "persisted": self.persisted(output_id, layouts),
                "plugins": {p: {"key": value, "loaded": session.loaded(p)}
                            for p, value in self.plugin_keys().items()},
                "backup": str(self.state_path), "backupPresent": self.state_path.exists()}

    def apply(self, selector=None, profile_path=PROFILE, dry_run=False):
        profile = load_profile(profile_path)
        session, version, output, output_id, before = self.preflight(selector, profile, mutation=True)
        targets = [{"desktop": e["desktop"], "tree": profile_tree(profile, e["tree"]["minimumSize"])}
                   for e in before]
        # Refuse an enabled old autostart, rather than leave a competing login handler.
        if (self.config_root / "autostart/screen-fit-right.desktop").exists():
            raise Error("Legacy screen-fit-right autostart exists; run python3 snap.py disable first")
        keys = self.plugin_keys()
        runtime = {p: session.loaded(p) for p in PLUGINS}
        for plugin in PLUGINS:
            if runtime[plugin]:
                installed_plugin(plugin)  # Can restore JS and declarative packages.
        if dry_run:
            return {"dryRun": True, "kwinVersion": version, "output": output["name"],
                    "targets": targets, "disablePlugins": keys, "backup": str(self.state_path)}
        with self.lock():
            state = self.state()
            if state is None or not state["outputs"]:
                state = {"schema": 1, "plugins": keys, "runtime": runtime, "outputs": {},
                         "recoveryConfig": self.recovery_copy()}
            if output["name"] not in state["outputs"]:
                state["outputs"][output["name"]] = {"uuid": output_id, "original": [], "expected": []}
            record = state["outputs"][output["name"]]
            if record["uuid"] != output_id:
                raise Error("Output identity differs from active backup; restore on original display first")
            original_ids = {e["desktop"] for e in record["original"]}
            new_originals = [e for e in before if e["desktop"] not in original_ids]
            record["original"].extend(new_originals)
            record["expected"].extend(new_originals)
            state["phase"] = "pending-apply"
            self.save(state)  # Durable originals BEFORE plugin or native mutations.
            for plugin in PLUGINS:
                if self.read_key(["Plugins"], plugin + "Enabled") != "false":
                    self.write_plugin(plugin, "false")
                session.unload(plugin)
            response = self.write(session, output, output_id, before, targets, require_full_area=True,
                                  claim=lambda report: self.claim_progress(state, record, before, targets, report))
            state["phase"] = "applied"
            self.save(state)
        return {"applied": True, "mutated": response["mutated"], "output": output["name"],
                "desktops": [e["desktop"] for e in targets], "backup": str(self.state_path),
                "persisted": True, "pluginsDisabled": list(PLUGINS)}

    def restore(self, selector=None):
        session, version, output, output_id, before = self.preflight(selector, None, mutation=True)
        with self.lock():
            state = self.state()
            if state is None or output["name"] not in state["outputs"]:
                return {"restored": False, "reason": "No active backup for selected output"}
            record = state["outputs"][output["name"]]
            if record["uuid"] != output_id:
                raise Error("Selected live display identity differs from backup; no changes made")
            live = {e["desktop"]: e["tree"] for e in before}
            expected = {e["desktop"]: e["tree"] for e in record["expected"]}
            targets = [e for e in record["original"] if e["desktop"] in live]
            for entry in targets:
                if not same(live[entry["desktop"]], expected.get(entry["desktop"])) and not same(
                        live[entry["desktop"]], entry["tree"]):
                    raise Error("Native layout was edited since apply; refusing to overwrite it. "
                                f"Original snapshot is in {self.state_path}")
            last_output = len(state["outputs"]) == 1
            plugin_paths = {}
            if last_output:
                for plugin, value in state["plugins"].items():
                    current = self.read_key(["Plugins"], plugin + "Enabled")
                    if current not in ("false", value):
                        raise Error(f"{plugin} setting changed since apply; refusing to overwrite it")
                    if state["runtime"][plugin] and not session.loaded(plugin):
                        plugin_paths[plugin] = installed_plugin(plugin)
            self.write(session, output, output_id, before, targets,
                       claim=lambda report: self.claim_progress(state, record, before, targets, report))
            if last_output:
                for plugin, value in state["plugins"].items():
                    self.write_plugin(plugin, value)
                    if plugin in plugin_paths:
                        session.start_plugin(plugin, *plugin_paths[plugin])
            del state["outputs"][output["name"]]
            state["phase"] = "restored" if not state["outputs"] else "applied"
            self.save(state)
        return {"restored": True, "output": output["name"], "desktops": [e["desktop"] for e in targets],
                "removedDesktopsSkipped": [e["desktop"] for e in record["original"] if e["desktop"] not in live],
                "pluginsRestored": last_output, "persisted": True, "backup": str(self.state_path)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("apply", "status", "restore"):
        part = sub.add_parser(name)
        part.add_argument("--output", help="live connector name; optional only with one active output")
        if name != "restore":
            part.add_argument("--profile", type=Path, default=PROFILE)
        if name == "apply":
            part.add_argument("--dry-run", action="store_true", help="read-only live preflight; no settings/state writes")
    args = parser.parse_args(argv)
    try:
        manager = Manager()
        if args.command == "apply":
            result = manager.apply(args.output, args.profile, args.dry_run)
        elif args.command == "status":
            result = manager.status(args.output, args.profile)
        else:
            result = manager.restore(args.output)
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0
    except (Error, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted; if a mutation began, backup is retained. Run status/restore.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
