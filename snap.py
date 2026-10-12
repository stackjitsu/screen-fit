#!/usr/bin/env python3
"""Manage the narrowly scoped screen-fit-right KWin 6.7.3 script."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

import measure


ROOT = Path(__file__).resolve().parent
PLUGIN = "screen-fit-right"
VERSION = "6.7.3"
MARKER = "/* SCREEN_FIT_CONFIG */"
TARGET = {"x": 1440, "y": 0, "width": 480, "height": 1080}
OUTPUT = {"name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1}
Error = measure.MeasurementError


def validate_output(metadata):
    measure.validate_output_metadata(metadata)
    if metadata["source"] != "kscreen-doctor -j":
        raise Error("Output source must be kscreen-doctor -j")
    active = [o for o in metadata["outputs"] if o["connected"] and o["enabled"]]
    if len(active) != 1:
        raise Error("Exactly one connected/enabled output is required")
    o = active[0]
    rect = measure.rectangle({"x": o["pos"]["x"], "y": o["pos"]["y"],
                              "width": o["size"]["width"], "height": o["size"]["height"]})
    if (o["name"] != OUTPUT["name"] or o["scale"] != 1 or
            any(rect[k] != OUTPUT[k] for k in TARGET)):
        raise Error("Required output is eDP-1 at 0,0, 1920x1080, scale 1")
    if isinstance(o.get("rotation"), bool) or o.get("rotation") != 1:
        raise Error("Required KScreen rotation is 1 (normal)")
    mode = o.get("current_mode")
    if (not isinstance(mode, dict) or not isinstance(mode.get("size"), dict) or
            "currentModeId" not in o or "id" not in mode or
            type(o["currentModeId"]) not in (str, int) or type(mode["id"]) not in (str, int) or
            not str(o["currentModeId"]).strip() or not str(mode["id"]).strip() or
            str(mode["id"]) != str(o["currentModeId"])):
        raise Error("Output must identify its current mode")
    size = mode["size"]
    mode_rect = measure.rectangle({"x": 0, "y": 0, "width": size.get("width"),
                                   "height": size.get("height")})
    if mode_rect["width"] != 1920 or mode_rect["height"] != 1080:
        raise Error("Required current mode is 1920x1080")


def configuration(path=measure.FITS_PATH):
    data = measure.load_fits(path)
    fit = data["fits"].get("right")
    if fit is None:
        raise Error("Capture an explicit right fit first")
    if any(fit["rectangle"][k] != v for k, v in TARGET.items()):
        raise Error("Required right frame is exactly 1440,0,480,1080")
    if not fit["application"].strip():
        raise Error("Right fit application must be non-empty")
    calibration = {"uuid": measure.canonical_uuid(fit["uuid"]), "application": fit["application"]}
    if any(type(fit.get(k)) is not bool or fit[k] for k in ("minimized", "fullscreen")):
        raise Error("Right fit must be captured non-minimized and non-fullscreen")
    validate_output(fit["output_metadata"])
    return {"schema": 1, "kwinVersion": VERSION, "target": dict(TARGET),
            "output": dict(OUTPUT), "calibration": calibration,
            "testOnly": False}


def render(source, config):
    if source.count(MARKER) != 1 or "var SCREEN_FIT_CONFIG = " + MARKER + " null;" not in source:
        raise Error("Script must contain exactly one agreed configuration marker")
    # Replace the placeholder expression too: an object followed by null is not valid JS.
    return source.replace(MARKER + " null", json.dumps(config, allow_nan=False, separators=(",", ":")))


def run_command(arguments):
    try:
        return subprocess.run([str(a) for a in arguments], capture_output=True, text=True,
                              timeout=20, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise Error(f"Command {arguments[0]} failed: {detail}") from exc


def package_metadata(package):
    metadata = json.loads((package / "metadata.json").read_text())
    plugin = metadata.get("KPlugin") if isinstance(metadata, dict) else None
    if not isinstance(plugin, dict) or plugin.get("Id") != PLUGIN:
        raise Error(f"Package metadata ID must be screen-fit-right: {package}")
    if (metadata.get("KPackageStructure") != "KWin/Script" or
            metadata.get("X-Plasma-MainScript") != "code/main.js" or
            plugin.get("EnabledByDefault") is not False):
        raise Error(f"Package must be non-default KWin/Script with code/main.js: {package}")
    version = plugin.get("Version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", version):
        raise Error(f"Package Version must be dotted numeric: {package}")
    segments = tuple(int(n) for n in version.split("."))
    if any(n > 2147483647 for n in segments):
        raise Error(f"Package Version segment exceeds Qt integer range: {package}")
    return metadata, segments


class Session:
    def __init__(self):
        try:
            import dbus
        except ImportError as exc:
            raise Error("Use system Python with its existing dbus module") from exc
        self.dbus = dbus
        try:
            self.bus = dbus.SessionBus()
            if not self.bus.name_has_owner("org.kde.KWin"):
                raise Error("No org.kde.KWin in this session")
            self.scripting = self.interface("/Scripting", "org.kde.kwin.Scripting")
            self.kwin = self.interface("/KWin", "org.kde.KWin")
        except dbus.DBusException as exc:
            raise Error(f"Cannot connect to KWin: {exc}") from exc

    def interface(self, path, name):
        try:
            return self.dbus.Interface(self.bus.get_object("org.kde.KWin", path), name)
        except self.dbus.DBusException as exc:
            raise Error(f"Cannot acquire KWin interface at {path}: {exc}") from exc

    def call(self, method, *args, **kwargs):
        try:
            return method(*args, timeout=5, **kwargs)
        except self.dbus.DBusException as exc:
            raise Error(f"KWin call failed: {exc}") from exc

    def version(self):
        info = str(self.call(self.kwin.supportInformation))
        match = re.search(r"^KWin version:\s*(\S+)\s*$", info, re.MULTILINE)
        if not match:
            raise Error("Cannot determine exact KWin version from supportInformation")
        return match[1]

    def loaded(self):
        return bool(self.call(self.scripting.isScriptLoaded, PLUGIN))

    def unload(self):
        if self.loaded():
            if not self.call(self.scripting.unloadScript, PLUGIN):
                raise Error("KWin refused to unload screen-fit-right")
            if self.loaded():
                raise Error("screen-fit-right remains loaded")

    def load_and_run(self, path):
        # Override introspection's cached one-argument loadScript overload.
        script_id = int(self.call(self.scripting.loadScript, str(path), PLUGIN, signature="ss"))
        if script_id < 0:
            raise Error("KWin refused to load screen-fit-right")
        script = self.interface(f"/Scripting/Script{script_id}", "org.kde.kwin.Script")
        self.call(script.run)
        if not self.loaded():
            raise Error("Script disappeared after run request")


class Manager:
    def __init__(self, root=ROOT, home=None, session_factory=Session, command=run_command,
                 screen=measure.screen_metadata):
        self.root = Path(root)
        home = Path.home() if home is None else Path(home)
        self.config_root = Path(os.environ.get("XDG_CONFIG_HOME", str(home / ".config")))
        self.data_root = Path(os.environ.get("XDG_DATA_HOME", str(home / ".local/share")))
        if not self.config_root.is_absolute() or not self.data_root.is_absolute():
            raise Error("XDG configuration/data roots must be absolute")
        self.kwinrc = self.config_root / "kwinrc"
        self.package_root = self.data_root / "kwin/scripts"
        self.installed = self.package_root / PLUGIN
        self.startup = self.config_root / "autostart" / (PLUGIN + ".desktop")
        self.session_factory, self.command, self.screen = session_factory, command, screen

    def startup_content(self):
        # Exec has its own quoting, followed by Desktop Entry string escaping.
        script = str((self.root / "snap.py").resolve())
        if any(c in script for c in "\n\r\x00"):
            raise Error("Startup script path contains unsupported characters")
        quoted = '"' + re.sub(r'([\\"`$])', r'\\\1', script.replace('%', '%%')) + '"'
        quoted = quoted.replace('\\', '\\\\')
        return ("[Desktop Entry]\nType=Application\nName=Screen Fit Right\n"
                "X-Screen-Fit-Managed=validated-start-v1\n"
                f"Exec=/usr/bin/python3 -B {quoted} start\n"
                "OnlyShowIn=KDE;\nX-KDE-autostart-phase=2\n").encode("utf-8")

    def startup_state(self):
        if self.startup.parent.is_symlink() or self.startup.is_symlink():
            raise Error("Refusing symlink startup file/directory")
        if not self.startup.exists():
            return {"present": False, "owned": False, "enabled": False}
        if not self.startup.is_file() or self.startup.read_bytes() != self.startup_content():
            raise Error("Unexpected startup file; not the exact owned template")
        return {"present": True, "owned": True, "enabled": True}

    def prepare_startup(self):
        try:
            state = self.startup_state()
        except Error as exc:
            # Preserve unexpected ordinary bytes, but never follow redirects.
            if not self.startup.parent.is_symlink() and not self.startup.is_symlink() and self.startup.is_file():
                backup = self.backup(self.startup)
                raise Error(f"{exc}; startup backup: {backup}") from exc
            raise
        return state, self.backup(self.startup) if state["present"] else None

    def write_startup(self):
        self.startup.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".screen-fit-", dir=self.startup.parent)
        try:
            with os.fdopen(fd, "wb") as destination:
                os.fchmod(destination.fileno(), 0o644)
                destination.write(self.startup_content())
                destination.flush()
                os.fsync(destination.fileno())
            os.replace(name, self.startup)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def remove_startup(self):
        if self.startup_state()["owned"]:
            self.startup.unlink()

    def enabled(self):
        return self.command(["kreadconfig6", "--file", self.kwinrc, "--group", "Plugins",
                             "--key", PLUGIN + "Enabled", "--default", "false"]).lower() == "true"

    def set_enabled(self, value):
        self.command(["kwriteconfig6", "--file", self.kwinrc, "--group", "Plugins",
                      "--key", PLUGIN + "Enabled", "--type", "bool", str(value).lower()])
        if self.enabled() != value:
            raise Error("KWin Plugins enabled key did not retain the requested value")

    def backup(self, path=None):
        path = self.kwinrc if path is None else Path(path)
        # Refuse redirects rather than following a symlink when backing up/editing kwinrc.
        if path.is_symlink():
            raise Error(f"Refusing symlink {path.name}")
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None  # No previous bytes exist; kwriteconfig may create the key/file.
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise Error(f"{path.name} must be a regular file")
            directory = self.root / "backups"
            if directory.is_symlink():
                raise Error("Refusing symlink backups directory")
            directory.mkdir(mode=0o700, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix=f"{path.name}-{time.time_ns()}-", suffix=".bak", dir=directory)
            with os.fdopen(fd, "wb") as destination:
                shutil.copyfileobj(source, destination)
                destination.flush()
                os.fsync(destination.fileno())
            return Path(name)

    def stage(self, destination, config):
        source = self.root / "kwin"

        metadata, version = package_metadata(source)
        if self.installed.is_symlink():
            raise Error("Refusing symlink installed package")
        if self.installed.exists():
            _, installed_version = package_metadata(self.installed)
            # KPackage rejects equal versions. Bump the higher revision before unload.
            version = max(version, installed_version)
            if version[-1] == 2147483647:
                raise Error("Package Version cannot be incremented within Qt integer range")
            metadata["KPlugin"]["Version"] = ".".join(str(n) for n in (*version[:-1], version[-1] + 1))
        text = render((source / "contents/code/main.js").read_text(), config)
        shutil.copytree(source, destination)
        (destination / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        (destination / "contents/code/main.js").write_text(text, encoding="utf-8")

    def start(self):
        config = configuration(self.root / "fits.json")
        validate_output(self.screen())
        session = self.session_factory()
        if session.version() != VERSION:
            raise Error("Start requires exact KWin 6.7.3")
        source = self.root / "kwin"
        _, source_version = package_metadata(source)
        if self.installed.is_symlink():
            raise Error("Refusing symlink installed package")
        _, installed_version = package_metadata(self.installed)
        if installed_version < source_version:
            raise Error("Installed package is older than source; enable an upgrade first")
        main = self.installed / "contents/code/main.js"
        expected = render((source / "contents/code/main.js").read_text(encoding="utf-8"), config)
        if main.is_symlink() or main.read_text(encoding="utf-8") != expected:
            raise Error("Installed main.js must match current source and production fit configuration")
        try:
            session.unload()
            session.load_and_run(main)
        except (Error, OSError, ValueError) as exc:
            try:
                session.unload()
            except (Error, OSError) as failure:
                raise Error(f"Start failed: {exc}; recovery unload failed: {failure}") from exc
            raise Error(f"Start failed: {exc}; own script unloaded") from exc
        return {"loaded": True, "run": "requested; not a proof of ongoing execution"}

    def enable(self):
        config = configuration(self.root / "fits.json")
        validate_output(self.screen())  # Exactly one fresh, one-shot KScreen read.
        session = self.session_factory()
        if session.version() != VERSION:
            raise Error("Enable requires exact KWin 6.7.3")
        with tempfile.TemporaryDirectory(prefix="screen-fit-") as temporary:
            package = Path(temporary) / PLUGIN
            self.stage(package, config)  # Validate sources before any session/config mutation.
            if self.installed.is_symlink():
                raise Error("Refusing symlink installed package")
            startup_state, startup_backup = self.prepare_startup()
            backup = self.backup()
            startup_created = False
            try:
                self.set_enabled(False)
                session.unload()  # Never unload another plugin or start all scripts.
                operation = "--upgrade" if self.installed.exists() else "--install"
                self.command(["kpackagetool6", "-t", "KWin/Script", "--packageroot",
                              self.package_root, operation, package])
                main = self.installed / "contents/code/main.js"
                if not main.is_file() or main.read_text(encoding="utf-8") != (package / "contents/code/main.js").read_text(encoding="utf-8"):
                    raise Error("Installed main.js does not match staged configuration")
                self.write_startup()
                startup_created = not startup_state["present"]
                session.load_and_run(main)
            except (Error, OSError, ValueError) as exc:
                recovery = []
                actions = [session.unload, lambda: self.set_enabled(False)]
                if startup_created:
                    actions.append(self.remove_startup)
                for action in actions:
                    try:
                        action()
                    except (Error, OSError) as failure:
                        recovery.append(str(failure))
                detail = "; recovery errors: " + "; ".join(recovery) if recovery else "; own script unloaded and native plugin key disabled"
                raise Error(f"Enable failed: {exc}{detail}; backup: {backup}; startup backup: {startup_backup}") from exc
        return {"installed": str(self.installed), "backup": str(backup) if backup else None,
                "startupBackup": str(startup_backup) if startup_backup else None,
                "startupEnabled": True, "nativePluginEnabled": False,
                "loaded": True, "run": "requested; not a proof of ongoing execution"}

    def disable(self):
        _, startup_backup = self.prepare_startup()
        backup = self.backup()
        failures = []

        def unload():
            self.session_factory().unload()

        for action in (unload, lambda: self.set_enabled(False), self.remove_startup):
            try:
                action()
            except (Error, OSError) as exc:
                failures.append(str(exc))
        if failures:
            raise Error(f"Disable incomplete (runtime unload/persistent startup): {'; '.join(failures)}; backup: {backup}; startup backup: {startup_backup}")
        return {"startupEnabled": False, "nativePluginEnabled": False,
                "loaded": False, "backup": str(backup) if backup else None,
                "startupBackup": str(startup_backup) if startup_backup else None,
                "geometry": "not restored"}

    def status(self):
        result = {"packageInstalled": (self.installed / "metadata.json").is_file(),
                  "packagePath": str(self.installed), "running": "unknown (loaded is not running)",
                  "autostartPath": str(self.startup),
                  "autostartPresent": self.startup.exists() or self.startup.is_symlink()}
        try:
            state = self.startup_state()
            result.update(autostartOwned=state["owned"], autostartEnabled=state["enabled"])
        except (Error, OSError) as exc:
            result.update(autostartOwned=False, autostartEnabled=None, autostartError=str(exc))
        for key, operation in (("nativePluginEnabled", self.enabled),
                               ("fitConfig", lambda: configuration(self.root / "fits.json"))):
            try:
                result[key] = operation()
            except (Error, OSError, ValueError) as exc:
                result[key] = None
                result[key + "Error"] = str(exc)
        try:
            session = self.session_factory()
            result["kwinVersion"] = session.version()
            result["versionSupported"] = result["kwinVersion"] == VERSION
            result["loaded"] = session.loaded()
        except Error as exc:
            result["sessionError"] = str(exc)
        try:
            validate_output(self.screen())
            result["liveOutputValid"] = True
        except Error as exc:
            result["liveOutputValid"] = False
            result["liveOutputError"] = str(exc)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "status", "start", "enable", "disable"),
                        help="validate is offline; status is read-only; start loads validated installed script; enable/disable change own startup/config")
    args = parser.parse_args(argv)
    try:
        result = configuration() if args.command == "validate" else getattr(Manager(), args.command)()
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0
    except (Error, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
