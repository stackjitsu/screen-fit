import copy
import errno
import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

import measure


UUID = "12345678-1234-4321-9876-123456789abc"


def output_metadata():
    return {"source": "kscreen-doctor -j", "measured_at": "2026-10-10T12:00:00Z",
            "outputs": [{"id": 1, "name": "eDP-1", "connected": True, "enabled": True,
                         "pos": {"x": 0, "y": 0}, "size": {"width": 1920, "height": 1080},
                         "scale": 1, "rotation": 1, "currentModeId": "1",
                         "current_mode": {"id": "1", "name": "1920x1080@120",
                                          "size": {"width": 1920, "height": 1080},
                                          "refreshRate": 120.06900024414062}}],
            "screen": {"id": 0, "currentSize": {"width": 1920, "height": 1080},
                       "maxActiveOutputsCount": 1, "minSize": {"width": 0, "height": 0},
                       "maxSize": {"width": 64000, "height": 64000}}}


def fit(x=0):
    return {"captured_at": "2026-10-10T12:00:00Z", "uuid": UUID,
            "application": "example.app", "desktops": ["desktop-id"],
            "rectangle": measure.rectangle({"x": x, "y": 0, "width": 960, "height": 1080}),
            "output_metadata": output_metadata(),
            "note": "User assessment, not proof of physical safety"}


class RectangleTests(unittest.TestCase):
    def test_negative_fractional_and_beyond_screen_are_preserved(self):
        result = measure.rectangle({"x": -120.5, "y": 0.25, "width": 3000.25, "height": 1087})
        self.assertEqual(result, {"x": -120.5, "y": 0.25, "width": 3000.25,
                                  "height": 1087, "right": 2879.75, "bottom": 1087.25})

    def test_invalid_rectangles_cannot_be_captured(self):
        for key, value in [("width", 0), ("height", -1), ("x", float("nan")),
                           ("y", float("inf")), ("width", True), ("height", "1080")]:
            with self.subTest(key=key, value=value):
                source = {"x": 0, "y": 0, "width": 960, "height": 1080, key: value}
                with self.assertRaises(measure.MeasurementError):
                    measure.rectangle(source)
        with self.assertRaises(measure.MeasurementError):
            measure.rectangle({"x": 1e308, "y": 0, "width": 1e308, "height": 10})
        with self.assertRaises(measure.MeasurementError):
            measure.rectangle({"x": 0, "y": 0, "width": 10})


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "fits.json"

    def test_merge_preserves_other_side_notes_and_extra_fields(self):
        left = fit(-10)
        left["personal_marker"] = "keep me"
        left["output_metadata"]["outputs"][0]["personal_marker"] = "keep this too"
        measure.save_fit("left", left, self.path)
        original = measure.load_fits(self.path)
        original["user_metadata"] = {"panel": "damaged"}
        self.path.write_text(json.dumps(original))
        right = fit(1100)
        measure.save_fit("right", right, self.path)
        measure.save_fit("right", fit(1200), self.path)
        saved = measure.load_fits(self.path)
        self.assertEqual(saved["fits"]["left"], left)
        self.assertEqual(saved["fits"]["right"]["rectangle"]["x"], 1200)
        self.assertEqual(saved["user_metadata"], original["user_metadata"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.path.parent.glob(".fits-*.tmp")), [])

    def test_malformed_existing_data_is_never_overwritten(self):
        invalid = fit()
        invalid["rectangle"]["right"] = 999
        for text in ("{broken", "[]", '{"version":2,"fits":{}}',
                     '{"version":1,"fits":{},"extra":NaN}',
                     '{"version":1,"fits":{},"extra":1e400}',
                     '{"version":1,"fits":{},"fits":{}}',
                     json.dumps({"version": 1, "fits": {"left": invalid}})):
            with self.subTest(text=text):
                self.path.write_text(text)
                with self.assertRaises(measure.MeasurementError):
                    measure.save_fit("right", fit(1100), self.path)
                self.assertEqual(self.path.read_text(), text)

    def test_invalid_saved_metadata_and_notes_are_never_overwritten(self):
        cases = []
        for metadata in ({}, {**output_metadata(), "outputs": []},
                         {**output_metadata(), "source": ""},
                         {**output_metadata(), "measured_at": "2026-10-10T12:00:00"}):
            cases.append({**fit(), "output_metadata": metadata})
        for key in ("source", "measured_at"):
            metadata = output_metadata()
            del metadata[key]
            cases.append({**fit(), "output_metadata": metadata})
        for key in ("pos", "size", "scale"):
            metadata = output_metadata()
            del metadata["outputs"][0][key]
            cases.append({**fit(), "output_metadata": metadata})
        metadata = output_metadata()
        metadata["outputs"][0]["scale"] = 0
        cases.extend([{**fit(), "output_metadata": metadata}, {**fit(), "note": 123},
                      {**fit(), "note": None}])
        for invalid in cases:
            with self.subTest(fit=invalid):
                text = json.dumps({"version": 1, "fits": {"left": invalid}})
                self.path.write_text(text)
                with self.assertRaises(measure.MeasurementError):
                    measure.save_fit("right", fit(1100), self.path)
                self.assertEqual(self.path.read_text(), text)
                self.assertEqual(list(self.path.parent.glob(".fits-*.tmp")), [])

    def test_failed_atomic_replace_leaves_original_and_no_temporary_file(self):
        measure.save_fit("left", fit(), self.path)
        original = self.path.read_bytes()
        with patch("measure.os.replace", side_effect=OSError(errno.EACCES, "Permission denied")):
            with self.assertRaisesRegex(measure.MeasurementError, "Cannot save"):
                measure.save_fit("right", fit(1100), self.path)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.glob(".fits-*.tmp")), [])

    def test_symlink_target_is_untouched(self):
        target = self.path.parent / "user.json"
        target.write_text("user-owned data")
        self.path.symlink_to(target)
        with self.assertRaisesRegex(measure.MeasurementError, "symlink"):
            measure.save_fit("left", fit(), self.path)
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(target.read_text(), "user-owned data")


class ErrorHandlingTests(unittest.TestCase):
    def test_discovery_filters_nonwindows_deduplicates_and_skips_vanished(self):
        vanished = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        get_info = Mock(side_effect=lambda uuid: {} if uuid == "{" + vanished + "}" else
                        {"uuid": UUID, "resourceClass": "example.app", "desktops": [],
                         "x": 0, "y": 0, "width": 960, "height": 1080})
        client = measure.KWin.__new__(measure.KWin)
        client.runner = SimpleNamespace(Match=Mock(return_value=[
            ("0_{" + UUID + "}",), ("0_" + UUID,), ("0_" + vanished,),
            ("0_not-a-uuid",), ("1_" + UUID,), ("desktop",)]))
        client.kwin = SimpleNamespace(getWindowInfo=get_info)
        client.properties = SimpleNamespace(GetAll=Mock(return_value={"desktops": []}))
        client.call = lambda method, *args: method(*args)
        snapshot = client.snapshot()
        self.assertEqual([w["uuid"] for w in snapshot["windows"]], [UUID])
        self.assertEqual(get_info.call_count, 2)
        get_info.side_effect = measure.MeasurementError("Session disconnected")
        with self.assertRaisesRegex(measure.MeasurementError, "Session disconnected"):
            client.snapshot()

    def test_explicit_uuid_and_unique_prefix_but_no_guessed_selection(self):
        windows = [{"uuid": UUID}]
        self.assertEqual(measure.select_window(windows, "{" + UUID.upper() + "}"), windows[0])
        self.assertEqual(measure.select_window(windows, UUID[:8]), windows[0])
        for selection in ("123", "aaaaaaaa", "example.app"):
            with self.assertRaises(measure.MeasurementError):
                measure.select_window(windows, selection)
        duplicate_prefix = copy.deepcopy(windows[0])
        duplicate_prefix["uuid"] = "12345678-abcd-4321-9876-123456789abc"
        with self.assertRaisesRegex(measure.MeasurementError, "Ambiguous"):
            measure.select_window([*windows, duplicate_prefix], "12345678")

    def test_session_error_is_short_and_does_not_write(self):
        errors = io.StringIO()
        with patch("measure.KWin", side_effect=measure.MeasurementError("No KDE session")), \
                patch("measure.save_fit") as save, redirect_stderr(errors):
            status = measure.main(["capture", "right", "--window", UUID])
        self.assertEqual(status, 1)
        self.assertEqual(errors.getvalue(), "Error: No KDE session\n")
        save.assert_not_called()

    def test_unavailable_output_metadata_aborts_capture_without_writing(self):
        client = Mock()
        client.snapshot.return_value = {"windows": [{"uuid": UUID}]}
        errors = io.StringIO()
        with patch("measure.KWin", return_value=client), \
                patch("measure.subprocess.run", side_effect=FileNotFoundError("kscreen-doctor")), \
                patch("measure.save_fit") as save, redirect_stderr(errors):
            status = measure.main(["capture", "right", "--window", UUID])
        self.assertEqual(status, 1)
        self.assertIn("Cannot read live output metadata", errors.getvalue())
        self.assertNotIn("Traceback", errors.getvalue())
        save.assert_not_called()

    def test_output_size_scale_and_mode_are_preserved_without_conversion(self):
        output = {"id": 1, "name": "test-output", "connected": True, "enabled": True,
                  "pos": {"x": -100, "y": 20}, "size": {"width": 1280, "height": 720},
                  "scale": 2, "rotation": 2, "currentModeId": "chosen",
                  "modes": [{"id": "chosen", "size": {"width": 2560, "height": 1440},
                             "refreshRate": 60}]}
        response = SimpleNamespace(stdout=json.dumps({"outputs": [output]}))
        with patch("measure.subprocess.run", return_value=response):
            measured = measure.screen_metadata()["outputs"][0]
        for key in ("pos", "size", "scale", "rotation"):
            self.assertEqual(measured[key], output[key])
        self.assertEqual(measured["current_mode"], output["modes"][0])

    def test_invalid_live_output_geometry_aborts_capture_without_writing(self):
        output = output_metadata()["outputs"][0]
        cases = [{}, {"outputs": []}, {"outputs": [{**output, "enabled": False}]},
                 {"outputs": [{**output, "connected": False}]}]
        for key in ("name", "pos", "size", "scale"):
            missing = copy.deepcopy(output)
            del missing[key]
            cases.append({"outputs": [missing]})
        for scale in (0, -1, True, "1", float("nan"), float("inf")):
            cases.append({"outputs": [{**output, "scale": scale}]})
        for key, value in (("pos", {"x": float("inf"), "y": 0}),
                           ("pos", {"x": 0}), ("size", {"width": 0, "height": 1080}),
                           ("size", {"width": 1920, "height": float("nan")}),
                           ("size", {"height": 1080})):
            cases.append({"outputs": [{**output, key: value}]})
        client = Mock()
        client.snapshot.return_value = {"windows": [{"uuid": UUID}]}
        for data in cases:
            with self.subTest(data=data):
                errors = io.StringIO()
                response = SimpleNamespace(stdout=json.dumps(data))
                with patch("measure.KWin", return_value=client), \
                        patch("measure.subprocess.run", return_value=response), \
                        patch("measure.save_fit") as save, redirect_stderr(errors):
                    status = measure.main(["capture", "right", "--window", UUID])
                self.assertEqual(status, 1)
                self.assertIn("Cannot read live output metadata", errors.getvalue())
                self.assertNotIn("Traceback", errors.getvalue())
                save.assert_not_called()
        client.window.assert_not_called()

    def test_live_geometry_without_mode_and_optional_note_are_valid(self):
        output = output_metadata()["outputs"][0]
        del output["currentModeId"]
        del output["current_mode"]
        output["pos"] = {"x": -100.5, "y": 20.25}
        inactive = {"name": "HDMI-A-1", "connected": False, "enabled": False,
                    "size": {"width": 0, "height": 0}}
        response = SimpleNamespace(stdout=json.dumps({"outputs": [output, inactive]}))
        with patch("measure.subprocess.run", return_value=response):
            metadata = measure.screen_metadata()
        self.assertEqual(metadata["outputs"][0]["pos"], output["pos"])
        self.assertIsNone(metadata["outputs"][0]["current_mode"])
        valid = fit()
        valid["output_metadata"] = metadata
        del valid["note"]
        data = {"version": 1, "fits": {"left": valid}}
        self.assertEqual(measure.validate_fits(data), data)

    def test_watch_reports_appearance_geometry_and_disappearance(self):
        a = {"uuid": UUID, "application": "test", "desktops": [], "minimized": False,
             "fullscreen": False, **measure.rectangle({"x": 0, "y": 0, "width": 10, "height": 10})}
        moved = {**a, **measure.rectangle({"x": 4.5, "y": 0, "width": 10, "height": 10})}
        b = {**a, "uuid": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"}
        client = Mock()
        client.snapshot.side_effect = [{"windows": windows, "desktops": []}
                                       for windows in ([a], [moved, b], [b])]
        clock = [0.0]

        def sleep(seconds):
            clock[0] += seconds

        output, errors = io.StringIO(), io.StringIO()
        with patch("measure.time.monotonic", side_effect=lambda: clock[0]), \
                patch("measure.time.sleep", side_effect=sleep), \
                redirect_stdout(output), redirect_stderr(errors):
            measure.watch(client, 0.6, 0.2, True)
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([event["event"] for event in events],
                         ["initial", "changed", "appeared", "disappeared"])
        self.assertEqual(events[1]["previous"]["x"], 0)
        self.assertEqual(events[1]["window"]["right"], 14.5)
        self.assertIn("3 polls, 3 changes", errors.getvalue())
        self.assertIn("does NOT detect physical flashing", errors.getvalue())

    def test_watch_rejects_unbounded_and_too_frequent_values(self):
        for args in (["--duration", "0"], ["--duration", "inf"], ["--duration", "301"],
                     ["--interval", "0.19"], ["--interval", "nan"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), patch("measure.KWin") as client:
                with self.assertRaises(SystemExit) as result:
                    measure.main(["watch", *args])
                self.assertEqual(result.exception.code, 2)
                client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
