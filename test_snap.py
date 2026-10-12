"""Manager tests use fake commands/session and temporary package/config files only."""

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import measure
import snap


def fixture():
    metadata = {"source": "kscreen-doctor -j", "measured_at": "2026-10-10T19:00:00Z",
                "outputs": [{"name": "eDP-1", "connected": True, "enabled": True,
                             "pos": {"x": 0, "y": 0}, "size": {"width": 1920, "height": 1080},
                             "scale": 1, "rotation": 1, "currentModeId": "1",
                             "current_mode": {"id": "1", "size": {"width": 1920, "height": 1080}}}]}
    return {"version": 1, "fits": {"right": {
        "captured_at": "2026-10-10T19:01:00Z",
        "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        "application": "screen-fit-calibration-fixture", "desktops": [],
        "rectangle": measure.rectangle(snap.TARGET), "minimized": False, "fullscreen": False,
        "output_metadata": metadata}}}


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.environment = patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data")})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.data = fixture()
        self.fits = self.root / "fits.json"
        self.save_fixture()
        code = self.root / "kwin/contents/code"
        code.mkdir(parents=True)
        (code / "main.js").write_text("var SCREEN_FIT_CONFIG = /* SCREEN_FIT_CONFIG */ null;\n")
        (self.root / "kwin/metadata.json").write_text(json.dumps({
            "KPlugin": {"Id": snap.PLUGIN, "Version": "1.0.0", "EnabledByDefault": False},
            "KPackageStructure": "KWin/Script", "X-Plasma-MainScript": "code/main.js"}))
        self.session = Mock()
        self.session.version.return_value = snap.VERSION
        self.session.loaded.return_value = False
        self.commands = []
        self.enabled = False
        self.screen = Mock(return_value=self.data["fits"]["right"]["output_metadata"])
        self.manager = snap.Manager(self.root, session_factory=lambda: self.session,
                                    command=self.command, screen=self.screen)
        self.manager.kwinrc.parent.mkdir()
        self.original = b"# preserve me\n[Other]\nKey=value\n[Plugins]\nkrohnkiteEnabled=true\n"
        self.manager.kwinrc.write_bytes(self.original)

    def save_fixture(self):
        self.fits.write_text(json.dumps(self.data))

    def command(self, args):
        args = [str(a) for a in args]
        self.commands.append(args)
        if args[0] == "kpackagetool6":
            if "--upgrade" in args:
                old = json.loads((self.manager.installed / "metadata.json").read_text())["KPlugin"]["Version"]
                new = json.loads((Path(args[-1]) / "metadata.json").read_text())["KPlugin"]["Version"]
                if tuple(map(int, new.split("."))) <= tuple(map(int, old.split("."))):
                    raise snap.Error("simulated KPackage rejects equal/older versions")
            if self.manager.installed.exists():
                shutil.rmtree(self.manager.installed)
            shutil.copytree(args[-1], self.manager.installed)
        elif args[0] == "kwriteconfig6":
            self.enabled = args[-1] == "true"
            # Simulate only official tool's key edit; the manager never rewrites this file.
            self.manager.kwinrc.write_bytes(self.original + f"{snap.PLUGIN}Enabled={args[-1]}\n".encode())
        elif args[0] == "kreadconfig6":
            return str(self.enabled).lower()
        return ""

    def test_exact_config_and_fit_source_untouched(self):
        before = self.fits.read_bytes()
        config = snap.configuration(self.fits)
        self.assertEqual(config, {"schema": 1, "kwinVersion": "6.7.3", "target": snap.TARGET,
                                  "output": snap.OUTPUT, "calibration": {
                                      "uuid": self.data["fits"]["right"]["uuid"],
                                       "application": "screen-fit-calibration-fixture"}, "testOnly": False})
        self.assertEqual(self.fits.read_bytes(), before)

    def test_strict_geometry_and_metadata(self):
        mutations = [lambda f: f["rectangle"].update(x=True),
                     lambda f: f["rectangle"].update(width=481, right=1921),
                     lambda f: f.update(application=""),
                     lambda f: f.update(fullscreen=True),
                     lambda f: f["output_metadata"].update(source="guessed"),
                     lambda f: f["output_metadata"]["outputs"][0].update(rotation=True),
                     lambda f: f["output_metadata"]["outputs"][0].update(rotation=2),
                     lambda f: f["output_metadata"]["outputs"][0].update(scale=float("inf")),
                     lambda f: f["output_metadata"]["outputs"][0].update(scale=True),
                     lambda f: f["output_metadata"]["outputs"][0]["pos"].update(x=1),
                     lambda f: f["output_metadata"]["outputs"][0]["current_mode"]["size"].update(width=True),
                     lambda f: f["output_metadata"]["outputs"][0]["current_mode"].update(id="2"),
                     lambda f: f["output_metadata"]["outputs"].append(copy.deepcopy(f["output_metadata"]["outputs"][0]))]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.data = fixture()
                mutation(self.data["fits"]["right"])
                self.save_fixture()
                with self.assertRaises(snap.Error):
                    snap.configuration(self.fits)

    def test_new_valid_capture_identity_is_embedded_without_hardcoding(self):
        self.data["fits"]["right"].update(uuid="{BBBBBBBB-BBBB-4BBB-8BBB-BBBBBBBBBBBB}",
                                          application="screen-fit-calibration-99999")
        self.save_fixture()
        config = snap.configuration(self.fits)
        self.assertEqual(config["calibration"], {"uuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                                               "application": "screen-fit-calibration-99999"})

    def test_render_valid_expression_and_unique_marker(self):
        config = snap.configuration(self.fits)
        generated = snap.render("var SCREEN_FIT_CONFIG = /* SCREEN_FIT_CONFIG */ null;", config)
        self.assertEqual(json.loads(generated.split(" = ", 1)[1][:-1]), config)
        for source in ("null", "/* SCREEN_FIT_CONFIG */", "var SCREEN_FIT_CONFIG = /* SCREEN_FIT_CONFIG */ null; /* SCREEN_FIT_CONFIG */"):
            with self.assertRaises(snap.Error):
                snap.render(source, config)

    @unittest.skipUnless(shutil.which("node"), "Node is needed to syntax-check the actual staged script")
    def test_actual_package_staging_and_javascript_syntax(self):
        source = snap.ROOT / "kwin/contents/code/main.js"
        original = source.read_bytes()
        original_metadata = (snap.ROOT / "kwin/metadata.json").read_bytes()
        fits_before = self.fits.read_bytes()
        manager = snap.Manager(snap.ROOT, command=Mock(), session_factory=Mock())
        config = snap.configuration(self.fits)
        staged = self.root / "actual-staged-package"
        manager.stage(staged, config)
        metadata = json.loads((staged / "metadata.json").read_text())
        self.assertEqual(metadata["KPlugin"]["Id"], snap.PLUGIN)
        self.assertEqual(metadata["KPackageStructure"], "KWin/Script")
        self.assertEqual(metadata["X-Plasma-MainScript"], "code/main.js")
        self.assertFalse(metadata["KPlugin"]["EnabledByDefault"])
        main = staged / "contents/code/main.js"
        text = main.read_text()
        self.assertNotIn(snap.MARKER, text)
        assignment = next(line for line in text.splitlines() if line.startswith("var SCREEN_FIT_CONFIG = "))
        self.assertEqual(json.loads(assignment.split(" = ", 1)[1][:-1]), config)
        checked = subprocess.run(["node", "--check", str(main)], capture_output=True,
                                 text=True, timeout=10)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual((snap.ROOT / "kwin/metadata.json").read_bytes(), original_metadata)
        self.assertEqual(self.fits.read_bytes(), fits_before)
        manager.command.assert_not_called()
        manager.session_factory.assert_not_called()

    def test_enable_install_upgrade_backup_and_scoped_calls(self):
        before = self.fits.read_bytes()
        source = (self.root / "kwin/contents/code/main.js").read_bytes()
        source_metadata = (self.root / "kwin/metadata.json").read_bytes()
        first = self.manager.enable()
        first_version = json.loads((self.manager.installed / "metadata.json").read_text())["KPlugin"]["Version"]
        self.assertEqual(Path(first["backup"]).read_bytes(), self.original)
        install = next(c for c in self.commands if c[0] == "kpackagetool6")
        self.assertEqual(install[:6], ["kpackagetool6", "-t", "KWin/Script", "--packageroot",
                                      str(self.manager.package_root), "--install"])
        self.session.load_and_run.assert_called_with(self.manager.installed / "contents/code/main.js")
        write = next(c for c in self.commands if c[0] == "kwriteconfig6")
        self.assertEqual(write, ["kwriteconfig6", "--file", str(self.manager.kwinrc), "--group", "Plugins",
                                 "--key", "screen-fit-rightEnabled", "--type", "bool", "false"])
        self.assertTrue(first["startupEnabled"])
        self.assertFalse(first["nativePluginEnabled"])
        self.assertEqual(self.manager.startup.read_text(),
                         "[Desktop Entry]\nType=Application\nName=Screen Fit Right\n"
                         "X-Screen-Fit-Managed=validated-start-v1\n"
                         f'Exec=/usr/bin/python3 -B "{self.root}/snap.py" start\n'
                         "OnlyShowIn=KDE;\nX-KDE-autostart-phase=2\n")
        self.assertEqual(self.manager.startup.stat().st_mode & 0o777, 0o644)
        self.assertTrue(self.manager.kwinrc.read_bytes().startswith(self.original))
        second = self.manager.enable()
        second_version = json.loads((self.manager.installed / "metadata.json").read_text())["KPlugin"]["Version"]
        self.assertEqual((first_version, second_version), ("1.0.0", "1.0.1"))
        self.assertNotEqual(first["backup"], second["backup"])
        self.assertEqual(Path(second["startupBackup"]).read_bytes(), self.manager.startup.read_bytes())
        self.assertEqual([c for c in self.commands if c[0] == "kpackagetool6"][-1][5], "--upgrade")
        self.assertEqual(self.screen.call_count, 2)
        self.assertEqual(self.fits.read_bytes(), before)
        self.assertEqual((self.root / "kwin/contents/code/main.js").read_bytes(), source)
        self.assertEqual((self.root / "kwin/metadata.json").read_bytes(), source_metadata)

    def test_simulated_installer_rejects_equal_version(self):
        self.manager.enable()
        with self.assertRaisesRegex(snap.Error, "rejects equal/older"):
            self.command(["kpackagetool6", "--upgrade", self.root / "kwin"])
        self.assertTrue((self.manager.installed / "contents/code/main.js").is_file())

    def test_higher_installed_version_gets_incremented(self):
        self.manager.enable()
        metadata_path = self.manager.installed / "metadata.json"
        metadata = json.loads(metadata_path.read_text())
        metadata["KPlugin"]["Version"] = "2.3.9"
        metadata_path.write_text(json.dumps(metadata))
        self.manager.enable()
        self.assertEqual(json.loads(metadata_path.read_text())["KPlugin"]["Version"], "2.3.10")

    def test_invalid_installed_metadata_prevents_upgrade_before_unload(self):
        self.manager.installed.mkdir(parents=True)
        valid = json.loads((self.root / "kwin/metadata.json").read_text())
        for change in (lambda m: m["KPlugin"].update(Id="another-plugin"),
                       lambda m: m.update(KPackageStructure="KPackage/Generic"),
                       lambda m: m["KPlugin"].update(Version="1.0-beta")):
            with self.subTest(change=change):
                metadata = copy.deepcopy(valid)
                change(metadata)
                (self.manager.installed / "metadata.json").write_text(json.dumps(metadata))
                with self.assertRaises(snap.Error):
                    self.manager.enable()
                self.session.unload.assert_not_called()
                self.assertEqual(self.commands, [])

    def test_version_and_live_output_fail_before_mutations(self):
        self.session.version.return_value = "6.7.3.1"
        with self.assertRaises(snap.Error):
            self.manager.enable()
        self.assertEqual(self.commands, [])
        self.session.unload.assert_not_called()
        self.session.version.return_value = snap.VERSION
        metadata = copy.deepcopy(self.screen.return_value)
        metadata["outputs"][0]["size"]["width"] = 2560
        self.screen.return_value = metadata
        with self.assertRaises(snap.Error):
            self.manager.enable()
        self.assertEqual(self.commands, [])

    def test_run_failure_unloads_and_disables_next_login(self):
        self.session.load_and_run.side_effect = snap.Error("run timed out")
        with self.assertRaisesRegex(snap.Error, "run timed out.*native plugin key disabled"):
            self.manager.enable()
        self.assertFalse(self.enabled)
        self.assertEqual(self.session.unload.call_count, 2)
        self.assertEqual(len(list((self.root / "backups").glob("*.bak"))), 1)
        self.assertFalse(self.manager.startup.exists())

    def test_dbus_object_acquisition_after_load_recovers_persistent_key(self):
        session = snap.Session.__new__(snap.Session)
        session.dbus = Mock()
        session.dbus.DBusException = RuntimeError
        session.bus = Mock()
        session.bus.get_object.side_effect = RuntimeError("object introspection failed")
        session.scripting = Mock()
        session.scripting.isScriptLoaded.side_effect = [False, True, False]
        session.scripting.loadScript.return_value = 0
        session.scripting.unloadScript.return_value = True
        session.version = Mock(return_value=snap.VERSION)
        self.manager.session_factory = lambda: session
        with self.assertRaisesRegex(snap.Error, "Script0.*introspection failed.*native plugin key disabled"):
            self.manager.enable()
        session.scripting.loadScript.assert_called_once_with(
            str(self.manager.installed / "contents/code/main.js"), snap.PLUGIN, signature="ss", timeout=5)
        session.scripting.unloadScript.assert_called_once_with(snap.PLUGIN, timeout=5)
        self.assertFalse(self.enabled)

    def test_install_failure_disables_and_reports_original_error(self):
        original_command = self.manager.command

        def failing_command(args):
            if args[0] == "kpackagetool6":
                raise snap.Error("install failed")
            return original_command(args)

        self.manager.command = failing_command
        self.enabled = True
        with self.assertRaisesRegex(snap.Error, "install failed.*native plugin key disabled"):
            self.manager.enable()
        self.assertFalse(self.enabled)
        self.session.load_and_run.assert_not_called()

    def test_bad_package_identity_does_not_mutate_session(self):
        (self.root / "kwin/metadata.json").write_text('{"KPlugin":{"Id":"other-plugin"}}')
        with self.assertRaisesRegex(snap.Error, "metadata ID"):
            self.manager.enable()
        self.session.unload.assert_not_called()
        self.assertEqual(self.commands, [])

    def test_disable_unload_failure_still_disables_future_login(self):
        self.enabled = True
        self.session.unload.side_effect = snap.Error("unload timed out")
        with self.assertRaisesRegex(snap.Error, "Disable incomplete.*unload timed out"):
            self.manager.disable()
        self.assertFalse(self.enabled)

    def test_disable_unavailable_session_still_backs_up_and_clears_key(self):
        self.enabled = True
        self.manager.session_factory = Mock(side_effect=snap.Error("No org.kde.KWin"))
        with self.assertRaisesRegex(snap.Error, "Disable incomplete.*No org.kde.KWin"):
            self.manager.disable()
        self.assertFalse(self.enabled)
        self.assertEqual([c[0] for c in self.commands], ["kwriteconfig6", "kreadconfig6"])
        backup = next((self.root / "backups").glob("*.bak"))
        self.assertEqual(backup.read_bytes(), self.original)

    def test_disable_backup_failure_never_edits_key_even_without_session(self):
        self.enabled = True
        self.manager.session_factory = Mock(side_effect=snap.Error("No KWin bus"))
        self.manager.backup = Mock(side_effect=snap.Error("backup failed"))
        with self.assertRaisesRegex(snap.Error, "backup failed"):
            self.manager.disable()
        self.assertTrue(self.enabled)
        self.assertEqual(self.commands, [])

    def test_disable_own_script_and_no_geometry_restore(self):
        result = self.manager.disable()
        self.session.unload.assert_called_once_with()
        self.session.load_and_run.assert_not_called()
        self.assertFalse(self.enabled)
        self.assertEqual(result["geometry"], "not restored")
        self.assertEqual(Path(result["backup"]).read_bytes(), self.original)

    def test_symlink_kwinrc_refused_before_mutation(self):
        self.manager.kwinrc.unlink()
        self.manager.kwinrc.symlink_to(self.fits)
        with self.assertRaisesRegex(snap.Error, "symlink kwinrc"):
            self.manager.enable()
        self.session.unload.assert_not_called()
        self.assertEqual(self.commands, [])

    def test_status_read_only_and_honest_loaded_state(self):
        self.session.loaded.return_value = True
        result = self.manager.status()
        self.assertTrue(result["loaded"])
        self.assertFalse(result["packageInstalled"])
        self.assertFalse(result["autostartPresent"])
        self.assertFalse(result["autostartOwned"])
        self.assertFalse(result["autostartEnabled"])
        self.assertFalse(result["nativePluginEnabled"])
        self.assertIn("unknown", result["running"])
        self.assertEqual([c[0] for c in self.commands], ["kreadconfig6"])
        self.session.unload.assert_not_called()
        self.assertFalse((self.root / "backups").exists())

    def install_fixture(self):
        self.manager.stage(self.manager.installed, snap.configuration(self.fits))

    def test_start_only_loads_configured_installed_script_without_writes(self):
        self.install_fixture()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.manager.start()
        self.assertTrue(result["loaded"])
        self.session.load_and_run.assert_called_once_with(self.manager.installed / "contents/code/main.js")
        self.session.unload.assert_called_once_with()
        self.screen.assert_called_once_with()
        self.assertEqual(self.commands, [])
        self.assertFalse(self.manager.startup.exists())
        self.assertFalse((self.root / "backups").exists())
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        # No window discovery occurs; the capture window need not exist.

    def test_start_rejects_live_rotations_before_load(self):
        self.install_fixture()
        for rotation in (4, 2, 8, False):
            with self.subTest(rotation=rotation):
                metadata = copy.deepcopy(fixture()["fits"]["right"]["output_metadata"])
                metadata["outputs"][0]["rotation"] = rotation
                self.screen.return_value = metadata
                with self.assertRaises(snap.Error):
                    self.manager.start()
                self.session.load_and_run.assert_not_called()
                self.session.unload.assert_not_called()
                self.assertEqual(self.commands, [])
                self.assertFalse((self.root / "backups").exists())

    def test_start_rejects_unconfigured_test_or_stale_profile_and_source(self):
        self.install_fixture()
        main = self.manager.installed / "contents/code/main.js"
        source = (self.root / "kwin/contents/code/main.js").read_text()
        valid = snap.configuration(self.fits)
        test_only = copy.deepcopy(valid)
        test_only["testOnly"] = True
        stale = copy.deepcopy(valid)
        stale["calibration"]["application"] = "old-capture"
        for text in (source, snap.render(source, test_only), snap.render(source, stale),
                     snap.render(source, valid) + "// stale source\n"):
            with self.subTest(text=text):
                main.write_text(text)
                with self.assertRaisesRegex(snap.Error, "production fit configuration"):
                    self.manager.start()
                self.session.load_and_run.assert_not_called()
                self.session.unload.assert_not_called()
                self.assertEqual(self.commands, [])

    def test_start_rejects_bad_package_identity_version_and_kwin(self):
        self.install_fixture()
        path = self.manager.installed / "metadata.json"
        valid = json.loads(path.read_text())
        for change in (lambda m: m["KPlugin"].update(Id="other"),
                       lambda m: m["KPlugin"].update(Version="0.9.0"),
                       lambda m: m["KPlugin"].update(Version="bad"),
                       lambda m: m["KPlugin"].update(EnabledByDefault=True)):
            metadata = copy.deepcopy(valid)
            change(metadata)
            path.write_text(json.dumps(metadata))
            with self.assertRaises(snap.Error):
                self.manager.start()
        path.write_text(json.dumps(valid))
        self.session.version.return_value = "6.7.30"
        with self.assertRaisesRegex(snap.Error, "exact KWin"):
            self.manager.start()
        self.session.load_and_run.assert_not_called()
        self.session.unload.assert_not_called()
        self.assertEqual(self.commands, [])

    def test_start_failed_run_unloads_without_persistence_writes(self):
        self.install_fixture()
        self.session.load_and_run.side_effect = snap.Error("run failed")
        with self.assertRaisesRegex(snap.Error, "Start failed.*run failed.*own script unloaded"):
            self.manager.start()
        self.assertEqual(self.session.unload.call_count, 2)
        self.assertEqual(self.commands, [])

    def test_disable_backs_up_owned_startup_and_preserves_unrelated(self):
        self.manager.enable()
        startup = self.manager.startup.read_bytes()
        unrelated = self.manager.startup.parent / "other.desktop"
        unrelated.write_bytes(b"unrelated login app\n")
        result = self.manager.disable()
        self.assertEqual(Path(result["startupBackup"]).read_bytes(), startup)
        self.assertFalse(self.manager.startup.exists())
        self.assertEqual(unrelated.read_bytes(), b"unrelated login app\n")
        self.assertFalse(result["startupEnabled"])
        self.assertFalse(result["nativePluginEnabled"])

    def test_unexpected_startup_backed_up_and_aborts_without_mutation(self):
        self.manager.startup.parent.mkdir()
        original = b"[Desktop Entry]\nType=Application\nExec=other\n"
        self.manager.startup.write_bytes(original)
        unrelated = self.manager.startup.parent / "other.desktop"
        unrelated.write_bytes(b"other")
        for operation in (self.manager.enable, self.manager.disable):
            with self.assertRaisesRegex(snap.Error, "Unexpected startup"):
                operation()
            self.assertEqual(self.manager.startup.read_bytes(), original)
            self.assertEqual(self.manager.kwinrc.read_bytes(), self.original)
            self.assertEqual(unrelated.read_bytes(), b"other")
            self.assertEqual(self.commands, [])
            self.session.unload.assert_not_called()
        backups = list((self.root / "backups").glob("*.bak"))
        self.assertEqual(len(backups), 2)
        self.assertTrue(all(p.read_bytes() == original for p in backups))
        status = self.manager.status()
        self.assertTrue(status["autostartPresent"])
        self.assertFalse(status["autostartOwned"])
        self.assertIsNone(status["autostartEnabled"])
        self.assertIn("Unexpected", status["autostartError"])

    def test_startup_symlink_aborts_and_preserves_target(self):
        self.manager.startup.parent.mkdir()
        self.manager.startup.symlink_to(self.fits)
        before = self.fits.read_bytes()
        for operation in (self.manager.enable, self.manager.disable):
            with self.assertRaisesRegex(snap.Error, "symlink startup"):
                operation()
        self.assertTrue(self.manager.startup.is_symlink())
        self.assertEqual(self.fits.read_bytes(), before)
        self.assertEqual(self.commands, [])

    def test_unavailable_session_still_removes_owned_startup(self):
        self.manager.enable()
        original = self.manager.startup.read_bytes()
        self.manager.session_factory = Mock(side_effect=snap.Error("No KWin"))
        with self.assertRaisesRegex(snap.Error, "Disable incomplete.*No KWin"):
            self.manager.disable()
        self.assertFalse(self.manager.startup.exists())
        self.assertFalse(self.enabled)
        self.assertTrue(any(p.read_bytes() == original for p in (self.root / "backups").glob("*.bak")))

    def test_failed_reenable_preserves_preexisting_owned_startup(self):
        self.manager.enable()
        original = self.manager.startup.read_bytes()
        self.session.load_and_run.side_effect = snap.Error("run failed")
        with self.assertRaises(snap.Error):
            self.manager.enable()
        self.assertEqual(self.manager.startup.read_bytes(), original)
        self.assertFalse(self.enabled)

    def test_enable_preserves_unrelated_autostart_and_quotes_exec(self):
        self.manager.startup.parent.mkdir()
        unrelated = self.manager.startup.parent / "other.desktop"
        unrelated.write_bytes(b"other")
        self.manager.enable()
        self.assertEqual(unrelated.read_bytes(), b"other")
        self.manager.root = self.root / 'space $cash `tick` "quote" %value'
        content = self.manager.startup_content().decode()
        self.assertIn('space \\\\$cash \\\\`tick\\\\` \\\\"quote\\\\" %%value/snap.py" start', content)


class SessionTests(unittest.TestCase):
    def fake(self):
        session = snap.Session.__new__(snap.Session)
        session.dbus = Mock()
        session.dbus.DBusException = RuntimeError
        session.scripting = Mock()
        session.kwin = Mock()
        session.scripting.isScriptLoaded.return_value = True
        session.scripting.loadScript.return_value = 0
        session.interface = Mock(return_value=Mock())
        return session

    def test_load_run_exact_object_path_and_plugin_identity(self):
        session = self.fake()
        session.load_and_run(Path("/data/kwin/scripts/screen-fit-right/contents/code/main.js"))
        session.scripting.loadScript.assert_called_once_with(
            "/data/kwin/scripts/screen-fit-right/contents/code/main.js", "screen-fit-right", signature="ss", timeout=5)
        session.interface.assert_called_once_with("/Scripting/Script0", "org.kde.kwin.Script")
        session.interface.return_value.run.assert_called_once_with(timeout=5)
        session.scripting.start.assert_not_called()

    def test_load_overrides_cached_one_argument_dbus_signature(self):
        class FakeProxy:
            introspected_signature = "s"

            def __init__(self):
                self.calls = []

            def __call__(self, *args, **kwargs):
                signature = kwargs.pop("signature", self.introspected_signature)
                if len(args) != len(signature):
                    raise TypeError("Argument count does not match cached D-Bus signature")
                self.calls.append((args, signature, kwargs))
                return 0

        session = self.fake()
        proxy = FakeProxy()
        session.scripting.loadScript = proxy
        with self.assertRaisesRegex(TypeError, "cached D-Bus signature"):
            session.call(proxy, "/main.js", snap.PLUGIN)
        session.load_and_run(Path("/main.js"))
        self.assertEqual(proxy.calls, [(("/main.js", snap.PLUGIN), "ss", {"timeout": 5})])
        session.interface.assert_called_once_with("/Scripting/Script0", "org.kde.kwin.Script")
        session.interface.return_value.run.assert_called_once_with(timeout=5)

    def test_negative_load_id_never_runs(self):
        session = self.fake()
        session.scripting.loadScript.return_value = -1
        with self.assertRaises(snap.Error):
            session.load_and_run(Path("/main.js"))
        session.interface.assert_not_called()

    def test_unload_targets_only_plugin(self):
        session = self.fake()
        session.scripting.isScriptLoaded.side_effect = [True, False]
        session.scripting.unloadScript.return_value = True
        session.unload()
        session.scripting.unloadScript.assert_called_once_with("screen-fit-right", timeout=5)

    def test_version_from_support_information(self):
        session = self.fake()
        session.kwin.supportInformation.return_value = "KWin Support Information:\nKWin version: 6.7.3\n"
        self.assertEqual(session.version(), "6.7.3")
        session.kwin.supportInformation.return_value = "KWin version: 6.7.30\n"
        self.assertNotEqual(session.version(), snap.VERSION)
        session.kwin.supportInformation.return_value = "unknown"
        with self.assertRaises(snap.Error):
            session.version()


if __name__ == "__main__":
    unittest.main()
