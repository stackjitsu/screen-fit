import copy
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import native_layout as native

DESKTOP = "11111111-1111-4111-8111-111111111111"
SECOND = "22222222-2222-4222-8222-222222222222"
OUTPUT_ID = "33333333-3333-4333-8333-333333333333"


def output(name="eDP-1", x=0):
    return {"name": name, "connected": True, "enabled": True, "pos": {"x": x, "y": 0},
            "size": {"width": 1920, "height": 1080}, "scale": 1, "rotation": 1}


def metadata(outputs=None):
    return {"source": "kscreen-doctor -j", "measured_at": "2026-10-12T00:00:00Z",
            "outputs": outputs or [output()]}


def original():
    tree = native.profile_tree(native.load_profile(), {"width": 0.15, "height": 0.15})
    tree["direction"] = 1
    tree["padding"] = 4
    tree["children"] = []
    for x, w in ((0, 0.25), (0.25, 0.5), (0.75, 0.25)):
        tree["children"].append({"geometry": {"x": x, "y": 0, "width": w, "height": 1},
                                 "direction": 1, "padding": 4,
                                 "minimumSize": {"width": 0.15, "height": 0.15}, "children": []})
    return tree


class FakeSession:
    """Runs actual JS on a semantics-aware mock; no template-only application test."""
    def __init__(self, owner):
        self.owner = owner

    def version(self):
        return "6.7.3"

    def loaded(self, plugin):
        return plugin in self.owner.loaded

    def unload(self, plugin):
        self.owner.unloads.append(plugin)
        self.owner.loaded.discard(plugin)

    def start_plugin(self, plugin, path, api="javascript"):
        self.owner.starts.append((plugin, api))
        self.owner.loaded.add(plugin)

    @contextmanager
    def script(self, request):
        self.owner.requests.append(copy.deepcopy(request))
        if request["operation"] == "write" and self.owner.edit_before_write:
            self.owner.edit_before_write()
            self.owner.edit_before_write = None
        completed = subprocess.run(["node", str(native.ROOT / "test_native_layout.js"), "--bridge"],
                                   input=json.dumps({"request": request, "layouts": self.owner.layouts,
                                                    "options": self.owner.options}),
                                   text=True, capture_output=True, check=True)
        response = json.loads(completed.stdout)
        self.owner.layouts = response["layouts"]
        if request["operation"] == "write":
            # Simulates the native save, via the writer's actual resulting tree.
            for entry in response["layouts"]:
                self.owner.saved[(entry["desktop"], OUTPUT_ID, "tiles")] = json.dumps(native.native_json(entry["tree"]))
                self.owner.saved[(entry["desktop"], OUTPUT_ID, "padding")] = str(entry["tree"]["padding"])
        try:
            if not response["report"]["ok"]:
                raise native.ScriptFailure(response["report"])
            yield response["report"]
        finally:
            self.owner.cleaned += 1


@unittest.skipUnless(shutil.which("node"), "Node required for actual JS API application tests")
class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.config = self.home / "config"
        self.config.mkdir()
        (self.config / "kwinrc").write_text("[Other]\nuserSetting=untouched\n")
        (self.config / "kwinoutputconfig.json").write_text(json.dumps([
            {"name": "outputs", "data": [{"connectorName": "eDP-1", "uuid": OUTPUT_ID}]}]))
        self.layouts = [{"desktop": DESKTOP, "tree": original()}]
        self.keys = {"screen-fit-right": "false", "krohnkite": "true", "unrelated": "true"}
        self.loaded = {"krohnkite", "unrelated"}
        self.options, self.saved = {}, {}
        self.requests, self.writes, self.unloads, self.starts = [], [], [], []
        self.cleaned = 0
        self.edit_before_write = None
        self.manager = native.Manager(session_factory=lambda: FakeSession(self), run=self.command,
                                      screen=metadata, config_root=self.config,
                                      state_root=self.home / "state", sleep=lambda _: None)
        self.dependencies = patch.object(native.shutil, "which", return_value="/mock/tool")
        self.dependencies.start()
        self.addCleanup(self.dependencies.stop)
        package = patch.object(native, "installed_plugin", return_value=(Path("/mock/main.qml"), "declarativescript"))
        package.start()
        self.addCleanup(package.stop)

    def command(self, args):
        groups = [args[i + 1] for i, arg in enumerate(args) if arg == "--group"]
        key = args[args.index("--key") + 1]
        if args[0] == "kreadconfig6":
            if groups == ["Plugins"]:
                return self.keys.get(key.removesuffix("Enabled"), "__SCREEN_FIT_ABSENT__")
            return self.saved.get((groups[1], groups[2], key), "__SCREEN_FIT_ABSENT__")
        self.assertEqual(args[0], "kwriteconfig6")
        self.assertEqual(groups, ["Plugins"], "never write native Tiling groups")
        self.writes.append(args)
        if "--delete" in args:
            self.keys.pop(key.removesuffix("Enabled"), None)
        else:
            self.keys[key.removesuffix("Enabled")] = args[-1]
        return ""

    def test_apply_restore_roundtrip_scoped_and_idempotent(self):
        before = copy.deepcopy(self.layouts)
        self.assertTrue(self.manager.apply("eDP-1")["persisted"])
        state = self.manager.state()
        self.assertEqual(state["outputs"]["eDP-1"]["original"], before)
        self.assertEqual(self.keys["unrelated"], "true")
        self.assertIn("unrelated", self.loaded)
        self.assertEqual(set(self.unloads), set(native.PLUGINS))
        self.assertFalse(self.manager.apply("eDP-1")["mutated"])
        self.assertEqual(self.manager.state()["outputs"]["eDP-1"]["original"], before)
        self.assertTrue(self.manager.restore("eDP-1")["restored"])
        self.assertEqual(self.layouts, before)
        self.assertEqual(self.keys["krohnkite"], "true")
        self.assertEqual(self.keys["screen-fit-right"], "false")
        self.assertEqual(self.starts, [("krohnkite", "declarativescript")])
        self.assertFalse(self.manager.restore("eDP-1")["restored"])
        self.assertEqual((self.config / "kwinrc").read_text(), "[Other]\nuserSetting=untouched\n")
        self.assertEqual(self.manager.state_path.stat().st_mode & 0o777, 0o600)

    def test_new_desktops_apply_and_restore_preserve_originals(self):
        self.manager.apply("eDP-1")
        self.layouts.append({"desktop": SECOND, "tree": original()})
        self.manager.apply("eDP-1")
        self.assertEqual(len(self.manager.state()["outputs"]["eDP-1"]["original"]), 2)
        self.manager.restore("eDP-1")
        self.assertEqual([e["tree"] for e in self.layouts], [original(), original()])

    def test_restore_preserves_nonuniform_per_node_padding(self):
        self.layouts[0]["tree"]["children"][0]["padding"] = 7
        before = copy.deepcopy(self.layouts)
        self.manager.apply("eDP-1")
        self.manager.restore("eDP-1")
        self.assertEqual(self.layouts, before)

    def test_genuine_partial_mutation_is_recoverable_from_reported_proof(self):
        self.layouts.append({"desktop": SECOND, "tree": original()})
        before = copy.deepcopy(self.layouts)
        self.options = {"failRemoveAt": 4}
        with self.assertRaisesRegex(native.ScriptFailure, "injected failure") as failure:
            self.manager.apply("eDP-1")
        proof = failure.exception.report["progress"]
        self.assertEqual([e["outcome"] for e in proof], ["complete", "partial"])
        record = self.manager.state()["outputs"]["eDP-1"]
        self.assertEqual(record["original"], before)
        self.assertEqual(record["expected"], [{"desktop": e["desktop"], "tree": e["tree"]} for e in proof])
        self.assertEqual([r["operation"] for r in self.requests], ["snapshot", "write"])
        self.options = {}
        self.assertTrue(self.manager.restore("eDP-1")["restored"])
        self.assertEqual(self.layouts, before)

    def test_stale_preflight_does_not_adopt_user_edit_and_restore_conflicts(self):
        self.manager.apply("eDP-1")
        expected = copy.deepcopy(self.manager.state()["outputs"]["eDP-1"]["expected"])
        self.requests.clear()
        self.edit_before_write = lambda: self.layouts[0]["tree"].update(padding=7)
        with self.assertRaisesRegex(native.ScriptFailure, "changed since preflight") as failure:
            self.manager.apply("eDP-1")
        self.assertFalse(failure.exception.report["mutated"])
        self.assertEqual(failure.exception.report["progress"], [])
        self.assertEqual(self.manager.state()["outputs"]["eDP-1"]["expected"], expected)
        self.assertEqual([r["operation"] for r in self.requests], ["snapshot", "write"])
        with self.assertRaisesRegex(native.Error, "edited since apply"):
            self.manager.restore("eDP-1")
        self.assertEqual(self.layouts[0]["tree"]["padding"], 7)

    def test_save_failure_after_later_user_edit_does_not_adopt_fresh_tree(self):
        def edit_while_waiting(_):
            self.layouts[0]["tree"]["padding"] = 7
        self.manager.sleep = edit_while_waiting
        with patch.object(self.manager, "persisted", return_value=[{"matches": False}]):
            with self.assertRaisesRegex(native.Error, "native save"):
                self.manager.apply("eDP-1")
        claimed = self.manager.state()["outputs"]["eDP-1"]["expected"][0]["tree"]
        self.assertEqual(claimed["padding"], 0)
        self.assertEqual(self.layouts[0]["tree"]["padding"], 7)
        with self.assertRaisesRegex(native.Error, "edited since apply"):
            self.manager.restore("eDP-1")

    def test_restore_skips_removed_and_leaves_unmanaged_new_desktops(self):
        self.manager.apply("eDP-1")
        self.layouts = [{"desktop": SECOND, "tree": original()}]
        result = self.manager.restore("eDP-1")
        self.assertEqual(result["removedDesktopsSkipped"], [DESKTOP])
        self.assertEqual(self.layouts, [{"desktop": SECOND, "tree": original()}])

    def test_restore_refuses_intervening_layout_edit(self):
        self.manager.apply("eDP-1")
        self.layouts[0]["tree"]["padding"] = 7
        with self.assertRaisesRegex(native.Error, "edited since apply"):
            self.manager.restore("eDP-1")
        self.assertEqual(self.layouts[0]["tree"]["padding"], 7)

    def test_restore_refuses_intervening_plugin_edit(self):
        self.manager.apply("eDP-1")
        self.keys["krohnkite"] = "external-choice"
        with self.assertRaisesRegex(native.Error, "setting changed"):
            self.manager.restore("eDP-1")

    def test_absent_plugin_key_restored_and_prior_runtime_reloaded(self):
        del self.keys["krohnkite"]
        self.manager.apply("eDP-1")
        self.manager.restore("eDP-1")
        self.assertNotIn("krohnkite", self.keys)
        self.assertIn("krohnkite", self.loaded)

    def test_status_and_dry_run_create_no_state_or_settings(self):
        result = self.manager.status("eDP-1")
        self.assertFalse(result["profileMatches"])
        self.assertTrue(self.manager.apply("eDP-1", dry_run=True)["dryRun"])
        self.assertFalse(self.manager.directory.exists())
        self.assertEqual(self.writes, [])
        self.assertEqual(self.unloads, [])
        self.assertTrue(all(r["operation"] == "snapshot" for r in self.requests))

    def test_missing_mutability_or_reduced_area_abort_before_plugin_changes(self):
        for option in ("missing", "readonly", "reduced"):
            self.options = {option: True}
            with self.assertRaises(native.Error):
                self.manager.apply("eDP-1")
            self.assertEqual(self.writes, [])
            self.assertFalse(self.manager.directory.exists())

    def test_persist_failure_keeps_originals_for_recovery(self):
        with patch.object(self.manager, "persisted", return_value=[{"matches": False}]):
            with self.assertRaisesRegex(native.Error, "native save"):
                self.manager.apply("eDP-1")
        self.assertEqual(self.manager.state()["phase"], "pending-apply")
        self.assertEqual(self.manager.state()["outputs"]["eDP-1"]["original"][0]["tree"], original())
        self.assertTrue(self.manager.restore("eDP-1")["restored"])

    def test_missing_dependency_fails_before_session_or_files(self):
        with patch.object(native.shutil, "which", return_value=None):
            with self.assertRaisesRegex(native.Error, "Missing kscreen-doctor"):
                self.manager.apply("eDP-1")
        self.assertEqual(self.requests, [])
        self.assertFalse(self.manager.directory.exists())


class PureTests(unittest.TestCase):
    def test_portable_profile_and_native_serialization(self):
        profile = native.load_profile()
        tree = native.profile_tree(profile, {"width": 0.15, "height": 0.15})
        self.assertEqual(native.native_json(tree), {"layoutDirection": "floating", "tiles": profile["tiles"]})
        self.assertEqual(tree["padding"], 0)
        self.assertEqual(len(tree["children"]), 2)
        self.assertNotRegex(json.dumps(profile), "uuid|timestamp|desktop|connector")
        self.assertEqual(native.native_json(original())["tiles"], [{"width": 0.25}, {"width": 0.5}, {"width": 0.25}])

    def test_selection_multiple_outputs_and_nonzero_origin(self):
        meta = metadata([output(), output("HDMI-A-1", 1920)])
        with self.assertRaisesRegex(native.Error, "eDP-1, HDMI-A-1"):
            native.select_output(meta)
        chosen = native.select_output(meta, "HDMI-A-1")
        native.check_output(chosen, native.load_profile())
        self.assertEqual(chosen["pos"]["x"], 1920)
        with self.assertRaises(native.Error):
            native.select_output(meta, "missing")

    def test_output_mismatches_are_never_scaled(self):
        for change in ({"size": {"width": 1280, "height": 720}}, {"scale": 1.25},
                       {"rotation": 2}, {"rotation": True}):
            with self.assertRaisesRegex(native.Error, "Recalibrate"):
                native.check_output({**output(), **change}, native.load_profile())

    def test_invalid_profile_and_minimum_constraints(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            for change in ({"schema": True}, {"padding": -1}, {"sessionUUID": "private"},
                           {"tiles": [{"x": 0, "y": 0, "width": 1, "height": 1}]},
                           {"tiles": [{"x": 0, "y": 0, "width": 0.5, "height": 1}] * 2}):
                path.write_text(json.dumps({**native.load_profile(), **change}))
                with self.assertRaises(native.Error):
                    native.load_profile(path)
        with self.assertRaisesRegex(native.Error, "minimumSize"):
            native.profile_tree(native.load_profile(), {"width": 0.3, "height": 0.15})

    @unittest.skipUnless(shutil.which("node"), "Node syntax check")
    def test_generated_script_syntax(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "native.js"
            path.write_text(native.render({"operation": "snapshot", "output": 'connector"name', "reporter": "mock"}))
            subprocess.run(["node", "--check", str(path)], check=True, capture_output=True)

    def test_version_baseline(self):
        session = object.__new__(native.Session)
        session.kwin = type("KWin", (), {"supportInformation": lambda self: None})()
        for version in ("6.6.0", "6.7.3", "6.8.1"):
            session.call = lambda *args, v=version: f"KWin version: {v}\nOperation Mode: Wayland"
            self.assertEqual(session.version(), version)
        for version in ("6.5.4", "5.27.0", "7.0.0"):
            session.call = lambda *args, v=version: f"KWin version: {v}\nOperation Mode: Wayland"
            with self.assertRaises(native.Error):
                session.version()


if __name__ == "__main__":
    unittest.main()
