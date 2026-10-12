import copy
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

# These tests never create a real desktop surface, even in a running KDE session.
os.environ["QT_QPA_PLATFORM"] = "offscreen"

try:
    from PySide6.QtCore import QTimer
    import calibrate
except ImportError as exc:
    if exc.name and exc.name.startswith("PySide6"):
        raise unittest.SkipTest("Optional calibration GUI tests require PySide6") from exc
    raise

import measure
from test_measure import UUID, fit, output_metadata


APP_ID = "screen-fit-calibration-test"


def frame(application=APP_ID, x=1200, width=300):
    return {"uuid": UUID, "application": application, "desktops": ["desktop-id"],
            "minimized": False, "fullscreen": False,
            **measure.rectangle({"x": x, "y": 30, "width": width, "height": 240})}


class WorkerTests(unittest.TestCase):
    def worker(self, client):
        worker = calibrate.CaptureWorker(APP_ID)
        worker.client = client
        results = []
        worker.completed.connect(lambda *result: results.append(result))
        return worker, results

    def test_exact_own_id_only_and_no_save_without_discovery(self):
        client = Mock()
        client.snapshot.return_value = {"windows": [frame("terminal"), frame(APP_ID + "-other")]}
        worker, results = self.worker(client)
        with patch("calibrate.measure.save_fit") as save:
            worker.perform("poll")
            self.assertEqual(results[-1], ("poll", None, ""))
            worker.perform("save")
        self.assertIn("Waiting", results[-1][2])
        client.window.assert_not_called()
        save.assert_not_called()

    def test_capture_rereads_only_own_uuid_and_preserves_left_fit(self):
        client = Mock()
        client.snapshot.return_value = {"windows": [frame("terminal"), frame()]}
        latest = frame(x=1300.5, width=260.25)
        client.window.side_effect = [frame(), latest]
        worker, results = self.worker(client)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fits.json"
            left = fit()
            left["user_field"] = {"keep": True}
            measure.save_fit("left", left, path)
            with patch("calibrate.measure.FITS_PATH", path), \
                    patch("calibrate.measure.screen_metadata", return_value=output_metadata()):
                worker.perform("poll")
                worker.perform("save")
            saved = measure.load_fits(path)
        self.assertEqual(saved["fits"]["left"], left)
        self.assertEqual(saved["fits"]["right"]["rectangle"], measure.rectangle(latest))
        self.assertEqual(saved["fits"]["right"]["application"], APP_ID)
        self.assertEqual(saved["fits"]["right"]["note"], calibrate.NOTE)
        self.assertEqual(results[-1], ("save", latest, ""))
        self.assertEqual(client.snapshot.call_count, 1)  # No discovery of other windows on save.
        self.assertEqual([call.args for call in client.window.call_args_list], [(UUID,), (UUID,)])

    def test_disappeared_or_changed_application_never_saves(self):
        for live in (None, frame("terminal")):
            with self.subTest(live=live):
                client = Mock()
                client.window.return_value = live
                worker, results = self.worker(client)
                worker.uuid = UUID
                with patch("calibrate.measure.screen_metadata", return_value=output_metadata()), \
                        patch("calibrate.measure.save_fit") as save:
                    worker.perform("save")
                self.assertIsNone(results[-1][1])
                self.assertTrue(results[-1][2])
                save.assert_not_called()


class OffscreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = calibrate.create_app(["screen-fit-offscreen-test"])

    def wait_for(self, predicate, timeout=2):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertTrue(predicate(), "Timed out waiting for the asynchronous GUI worker")

    def dispose(self, window):
        window.close()
        self.assertTrue(window.thread.wait(2000))
        self.app.processEvents()

    def test_small_resizable_window_waits_without_compositor_and_cannot_save(self):
        with patch("calibrate.measure.KWin", side_effect=measure.MeasurementError("No KDE session")), \
                patch("calibrate.measure.save_fit") as save:
            window = calibrate.CalibrationWindow(self.app.desktopFileName())
            try:
                self.assertEqual(window.size().width(), 420)
                self.assertEqual(window.size().height(), 260)
                self.assertEqual(window.minimumWidth(), 180)
                self.assertEqual(window.minimumHeight(), 120)
                self.assertFalse(window.save_button.isEnabled())
                window.show()
                self.wait_for(lambda: "No KDE session" in window.status.text())
                self.assertIn("Waiting", window.status.text())
                window.resize(180, 120)
                self.app.processEvents()
                self.assertEqual((window.width(), window.height()), (180, 120))
                self.assertTrue(window.rect().contains(window.save_button.geometry()))
                window.save_button.click()
                window.request_save()
                self.assertFalse(window.save_button.isEnabled())
                save.assert_not_called()
                self.assertEqual(self.app.desktopFileName(), f"screen-fit-calibration-{os.getpid()}")
            finally:
                self.dispose(window)

    def test_slow_poll_keeps_ui_responsive_and_requests_do_not_overlap(self):
        started, release = threading.Event(), threading.Event()
        client = Mock()

        def snapshot():
            started.set()
            release.wait(2)
            return {"windows": []}

        client.snapshot.side_effect = snapshot
        with patch("calibrate.measure.KWin", return_value=client):
            window = calibrate.CalibrationWindow(self.app.desktopFileName())
            try:
                window.show()
                self.wait_for(started.is_set)
                heartbeat = []
                QTimer.singleShot(0, lambda: heartbeat.append(True))
                for _ in range(10):
                    window.poll()
                self.wait_for(lambda: bool(heartbeat))
                self.assertTrue(window.busy)
                self.assertEqual(client.snapshot.call_count, 1)
                release.set()
                self.wait_for(lambda: not window.busy)
                self.assertFalse(window.save_button.isEnabled())
            finally:
                release.set()
                self.dispose(window)

    def test_save_enabled_only_for_measured_frame_and_success_leaves_window_open(self):
        app_id = self.app.desktopFileName()
        client = Mock()
        measured = frame(app_id)
        latest = {**frame(app_id, x=1340, width=240)}
        client.snapshot.return_value = {"windows": [measured]}
        client.window.return_value = copy.deepcopy(measured)
        with patch("calibrate.measure.KWin", return_value=client), \
                patch("calibrate.measure.screen_metadata", return_value=output_metadata()), \
                patch("calibrate.measure.save_fit") as save:
            window = calibrate.CalibrationWindow(app_id)
            try:
                window.show()
                self.wait_for(window.save_button.isEnabled)
                self.assertIn("x 1200", window.geometry_label.text())
                client.window.return_value = latest
                window.save_button.click()
                self.assertFalse(window.save_button.isEnabled())
                self.wait_for(lambda: window.status.text().startswith("Saved "))
                self.assertTrue(window.isVisible())
                self.assertTrue(window.save_button.isEnabled())
                self.assertIn("240 × 240", window.status.text())
                self.assertIn("right 1580", window.geometry_label.text())
                save.assert_called_once()
                self.assertEqual(save.call_args.args[0], "right")
                self.assertEqual(save.call_args.args[1]["rectangle"], measure.rectangle(latest))
            finally:
                self.dispose(window)

    def test_save_error_remains_readable_after_next_successful_poll(self):
        app_id = self.app.desktopFileName()
        client = Mock()
        client.snapshot.return_value = {"windows": [frame(app_id)]}
        client.window.return_value = frame(app_id)
        with patch("calibrate.measure.KWin", return_value=client), \
                patch("calibrate.measure.screen_metadata", return_value=output_metadata()), \
                patch("calibrate.measure.save_fit", side_effect=measure.MeasurementError("Malformed fits file")):
            window = calibrate.CalibrationWindow(app_id)
            try:
                window.show()
                self.wait_for(window.save_button.isEnabled)
                window.save_button.click()
                self.wait_for(lambda: window.status.text().startswith("Save error:"))
                window.poll()
                self.wait_for(window.save_button.isEnabled)
                self.assertEqual(window.status.text(), "Save error: Malformed fits file")
                self.assertTrue(window.isVisible())
            finally:
                self.dispose(window)


if __name__ == "__main__":
    unittest.main()
