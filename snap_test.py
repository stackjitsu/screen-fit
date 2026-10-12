#!/usr/bin/env python3
"""Future opt-in calibration-only KWin harness; all window drags are human-only."""

import argparse
import json
from pathlib import Path
import sys
import tempfile
import uuid


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("uuid", help="Fresh calibration full lowercase UUID, without braces")
    parser.add_argument("application", help="Exact printed screen-fit-calibration-PID ID")
    args = parser.parse_args(argv)

    import snap
    import measure

    root = Path(__file__).resolve().parent
    selected, application = args.uuid, args.application
    if measure.canonical_uuid(selected) != selected:
        raise SystemExit("Supply the new full lowercase UUID without braces")
    prefix = "screen-fit-calibration-"
    suffix = application[len(prefix):] if application.startswith(prefix) else ""
    if not suffix.isascii() or not suffix.isdigit() or int(suffix) <= 0:
        raise SystemExit("Supply the exact printed screen-fit-calibration-PID ID")

    session = snap.Session()

    def own_frame():
        info = session.call(session.kwin.getWindowInfo, "{" + selected + "}")
        if not info:
            raise SystemExit("Selected calibration window closed; no fallback")
        if (measure.canonical_uuid(info.get("uuid", "")) != selected or
                str(info.get("resourceClass", "")) != application or
                str(info.get("pid", "")) != suffix or
                ("desktopFile" in info and str(info["desktopFile"]) != application)):
            raise SystemExit("Exact calibration UUID/application/PID/desktop file mismatch")
        if bool(info.get("minimized", False)) or bool(info.get("fullscreen", False)):
            raise SystemExit("Calibration must be non-minimized and non-fullscreen")
        return measure.rectangle(info)

    config = snap.configuration(root / "fits.json")
    snap.validate_output(measure.screen_metadata())
    if session.version() != snap.VERSION:
        raise SystemExit("Test requires exact KWin 6.7.3")
    config["calibration"] = {"uuid": selected, "application": application}
    config["testOnly"] = True
    source = snap.render((root / "kwin/contents/code/main.js").read_text(), config)
    name = "screen-fit-TEST-" + str(uuid.uuid4())
    if session.call(session.scripting.isScriptLoaded, name):
        raise SystemExit("Unique test name already loaded; refusing to touch it")

    with tempfile.TemporaryDirectory(prefix="screen-fit-TEST-") as temporary:
        path = Path(temporary) / "main.js"
        path.write_text(source, encoding="utf-8")
        with open("/dev/tty", "r+") as tty:
            def prompt(text):
                tty.write(text + "\n")
                tty.flush()
                if not tty.readline():
                    raise SystemExit("Test prompt closed")

            prompt("Ready the calibration window only; press Enter before loading the test.")
            print(json.dumps({"before": own_frame()}, allow_nan=False), flush=True)
            if session.loaded() is not False:
                raise SystemExit("Production handler is loaded; isolated test refused")
            print("Unique test plugin: " + name, flush=True)
            try:
                script_id = int(session.call(session.scripting.loadScript, str(path), name, signature="ss"))
                if script_id < 0:
                    raise SystemExit("KWin refused the unique test script")
                script = session.interface(f"/Scripting/Script{script_id}", "org.kde.kwin.Script")
                session.call(script.run)
                if not session.call(session.scripting.isScriptLoaded, name):
                    raise SystemExit("Test script disappeared after run request")
                prompt("Drag ONLY the calibration title bar to native RIGHT, release, "
                       "wait for it to settle, then press Enter here (Ctrl-C also unloads).")
                after = own_frame()
                print(json.dumps({"after": after, "targetMatches": all(
                    after[key] == value for key, value in config["target"].items())},
                    allow_nan=False), flush=True)
            finally:
                if session.call(session.scripting.isScriptLoaded, name):
                    if not session.call(session.scripting.unloadScript, name):
                        raise RuntimeError("KWin refused to unload " + name)
                if session.call(session.scripting.isScriptLoaded, name):
                    raise RuntimeError("Unique test remains loaded: " + name)
                print("Unloaded/absent: " + name, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
