#!/usr/bin/env python3
"""A manually positioned/resized right-fit calibration window for KDE Wayland."""

import os
import sys

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication, QLabel, QLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget

import measure


TITLE = "Screen Fit — Right Calibration"
NOTE = ("User-selected right calibration rectangle, manually positioned/resized in Screen Fit. "
        "Geometry measurement only; no physical safety or flicker conclusion.")


def create_app(arguments):
    app = QApplication(arguments)
    app.setApplicationName(TITLE)
    app.setDesktopFileName(f"screen-fit-calibration-{os.getpid()}")
    return app


class CaptureWorker(QObject):
    completed = Signal(str, object, str)

    def __init__(self, app_id):
        super().__init__()
        self.app_id = app_id
        self.client = None
        self.uuid = None

    def own_window(self, discover=False):
        if self.uuid is None and discover:
            matches = [w for w in self.client.snapshot()["windows"]
                       if w["application"] == self.app_id]
            if len(matches) > 1:
                raise measure.MeasurementError("More than one window has this application ID; cannot select safely")
            if matches:
                self.uuid = matches[0]["uuid"]
        if self.uuid is None:
            return None
        window = self.client.window(self.uuid)
        if window is None:
            self.uuid = None
            return None
        if window["application"] != self.app_id:
            self.uuid = None
            raise measure.MeasurementError("Window application ID no longer matches this calibrator")
        measure.rectangle(window)
        return window

    @Slot(str)
    def perform(self, action):
        try:
            if QThread.currentThread().isInterruptionRequested():
                self.completed.emit(action, None, "")
                return
            if self.client is None:
                self.client = measure.KWin()  # Created and used only on the worker thread.
            if action == "poll":
                window = self.own_window(discover=True)
            elif action == "save":
                if self.uuid is None:
                    raise measure.MeasurementError("Waiting for this window's KWin frame")
                metadata = measure.screen_metadata()
                window = self.own_window()  # Re-read ONLY our UUID, after the output read.
                if window is None:
                    raise measure.MeasurementError("Calibration window vanished before saving")
                if QThread.currentThread().isInterruptionRequested():
                    self.completed.emit(action, None, "")
                    return
                fit = {"captured_at": measure.utc_now(), "uuid": window["uuid"],
                       "application": window["application"], "desktops": window["desktops"],
                       "rectangle": measure.rectangle(window), "minimized": window["minimized"],
                       "fullscreen": window["fullscreen"], "output_metadata": metadata, "note": NOTE}
                measure.save_fit("right", fit, measure.FITS_PATH)
            else:
                raise measure.MeasurementError("Unknown calibration request")
            self.completed.emit(action, window, "")
        except Exception as exc:
            self.completed.emit(action, None, str(exc))


class CalibrationWindow(QWidget):
    requested = Signal(str)

    def __init__(self, app_id):
        super().__init__()
        self.setWindowTitle(TITLE)
        self.setMinimumSize(180, 120)
        self.resize(420, 260)
        self.setAutoFillBackground(True)
        self.setStyleSheet("""
            QWidget { background: #303336; color: #e2e2e2; }
            QPushButton { background: #465765; border: 1px solid #89939a;
                          border-radius: 3px; padding: 5px; font-weight: bold; }
            QPushButton:disabled { background: #373b3e; color: #94999d; }
        """)
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        def label(text):
            item = QLabel(text)
            item.setTextFormat(Qt.TextFormat.PlainText)
            item.setWordWrap(True)
            item.setMinimumSize(0, 0)
            item.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
            return item

        self.hint = label("Drag the title bar to the right patch; resize the borders.")
        self.geometry_label = label("KWin FRAME: waiting for discovery…")
        self.status = label("Waiting for this window's KWin frame; saving is disabled.")
        self.save_button = QPushButton("Save right fit")
        self.save_button.setMinimumSize(0, 30)
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(self.request_save)
        layout.addWidget(self.hint, 1)
        layout.addWidget(self.geometry_label, 2)
        layout.addWidget(self.save_button)
        layout.addWidget(self.status, 2)

        self.current = None
        self.busy = False
        self.pending_save = False
        self.closing = False
        self.save_status = ""
        self.thread = QThread(self)
        self.worker = CaptureWorker(app_id)
        self.worker.moveToThread(self.thread)
        self.requested.connect(self.worker.perform, Qt.ConnectionType.QueuedConnection)
        self.worker.completed.connect(self.receive, Qt.ConnectionType.QueuedConnection)
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.start()
        self.timer = QTimer(self)
        self.timer.setInterval(750)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        QTimer.singleShot(0, self.poll)

    def submit(self, action):
        if self.busy or self.closing:
            return
        self.busy = True
        self.requested.emit(action)

    @Slot()
    def poll(self):
        self.submit("poll")  # Busy ticks are skipped, never queued up.

    @Slot()
    def request_save(self):
        if self.closing or self.current is None or self.pending_save:
            return
        self.save_button.setEnabled(False)
        self.status.setText("Reading this window and live output metadata for saving…")
        if self.busy:
            self.pending_save = True
        else:
            self.submit("save")

    @Slot(str, object, str)
    def receive(self, action, window, error):
        self.busy = False
        if self.closing:
            return
        self.current = window
        if window is None:
            self.pending_save = False
            self.save_button.setEnabled(False)
            self.geometry_label.setText("KWin FRAME: waiting for discovery…")
            prefix = "Save error" if action == "save" else "Waiting for KWin"
            message = (f"{prefix}: {error}" if error else
                       "Waiting for this window's KWin frame; saving is disabled.")
            if action == "save":
                self.save_status = message
            self.status.setText(message)
            return
        r = measure.rectangle(window)
        text = (f"KWin FRAME: x {r['x']} · y {r['y']}\n"
                f"width {r['width']} · height {r['height']}\n"
                f"right {r['right']} · bottom {r['bottom']} (exclusive)")
        if self.geometry_label.text() != text:
            self.geometry_label.setText(text)
        if self.pending_save:
            self.pending_save = False
            self.submit("save")
            return
        if action == "save":
            self.save_status = f"Saved {measure.FITS_PATH} — {r['width']} × {r['height']} frame."
        self.status.setText(self.save_status or "Resize to your chosen patch, then Save right fit.")
        self.save_button.setEnabled(True)

    def closeEvent(self, event):
        self.closing = True
        self.timer.stop()
        self.thread.requestInterruption()
        self.thread.quit()  # Finish any bounded read asynchronously; never block the UI.
        super().closeEvent(event)


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "wayland")
    app = create_app(sys.argv)
    if app.platformName() != "wayland":
        print("Error: launch with QT_QPA_PLATFORM=wayland inside KDE Wayland.", file=sys.stderr)
        return 1
    app.setQuitOnLastWindowClosed(False)
    window = CalibrationWindow(app.desktopFileName())
    window.thread.finished.connect(app.quit)
    print(f"{TITLE}\nApp ID: {app.desktopFileName()}", flush=True)
    window.show()  # Only size is requested; the compositor chooses initial placement.
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
