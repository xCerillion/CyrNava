"""Native display preferences. No editor transactions or document access."""

import json
import os
from dataclasses import asdict, dataclass, replace

from .storage import open_private


@dataclass(frozen=True)
class Preferences:
    zoom: int = 100
    font: int | None = None

    @classmethod
    def load(cls, root):
        path = root / "display.json"
        try:
            if path.exists():
                with os.fdopen(open_private(path), "rb") as stream:
                    raw = stream.read(1025)
                if len(raw) > 1024:
                    return cls()
                data = json.loads(raw)
                if not isinstance(data, dict):
                    return cls()
                zoom, font = data.get("zoom"), data.get("font")
                if (
                    type(data.get("version")) is int
                    and data["version"] == 1
                    and type(zoom) is int
                    and zoom in range(80, 151, 10)
                    and "font" in data
                    and (font is None or (type(font) is int and 12 <= font <= 28))
                ):
                    return cls(zoom, font)
        except (ValueError, OSError, RecursionError):
            pass
        return cls()


class Display:
    def __init__(self, window, profile):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        self.window = window
        self.profile = profile
        self.prefs = Preferences.load(profile.root)
        self.baseline = QApplication.font()
        self.font_generation = 0
        self.closed = False
        self.dirty = False
        self.save_timer = QTimer(window)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(250)
        self.save_timer.timeout.connect(self.flush)
        self.build_controls()
        self.menu.aboutToShow.connect(self.refresh_default)
        self.menu.aboutToHide.connect(self.finish_interaction)
        window.page.loadStarted.connect(self.invalidate_theme)
        window.page.loadFinished.connect(self.loaded)
        self.apply_zoom()
        self.labels()

    def build_controls(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QAction, QKeySequence
        from PySide6.QtWidgets import (
            QFrame,
            QHBoxLayout,
            QLabel,
            QMenu,
            QPushButton,
            QSizePolicy,
            QSlider,
            QVBoxLayout,
            QWidget,
            QWidgetAction,
        )

        class ViewMenu(QMenu):
            def fit_to_screen(self):
                if not self.isVisible():
                    return
                self.adjustSize()
                area = self.screen().availableGeometry()
                rect = self.geometry()
                if rect.right() > area.right():
                    rect.moveRight(area.right())
                if rect.bottom() > area.bottom():
                    rect.moveBottom(area.bottom())
                if rect.topLeft() != self.pos():
                    self.move(rect.topLeft())

            def eventFilter(self, watched, event):
                if event.type() in (QEvent.Type.Hide, QEvent.Type.WindowDeactivate):
                    self.close()
                return False

            # QMenu normally traverses actions. Here the controls share one action.
            def focusNextPrevChild(self, forward):
                return QWidget.focusNextPrevChild(self, forward)

            def keyPressEvent(self, event):
                if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                    self.focusNextPrevChild(
                        event.key() == Qt.Key.Key_Tab
                        and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                    )
                    return
                if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    control = self.focusWidget()
                    if isinstance(control, QPushButton):
                        control.click()
                    return
                super().keyPressEvent(event)

        self.menu = ViewMenu("&View", self.window.menuBar())
        self.window.menuBar().addMenu(self.menu)
        self.window.installEventFilter(self.menu)
        panel = QWidget()
        panel.setMinimumWidth(296)
        panel.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)

        def heading(text):
            row = QHBoxLayout()
            row.addWidget(QLabel(f"<b>{text}</b>"))
            row.addStretch()
            value = QLabel()
            row.addWidget(value)
            layout.addLayout(row)
            return value

        def separator():
            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            line.setFrameShadow(QFrame.Shadow.Sunken)
            layout.addWidget(line)

        def zoom_button(text, name, value, *keys):
            button = QPushButton(text)
            if value:
                button.setSizePolicy(
                    QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
                )
            button.setAccessibleName(name)
            button.setToolTip(f"{name} ({keys[0]})")
            shortcut = QAction(name, self.window)
            shortcut.setShortcuts([QKeySequence(key) for key in keys])
            self.window.addAction(shortcut)
            panel.addAction(shortcut)
            shortcut.triggered.connect(button.click)
            button.clicked.connect(lambda: self.zoom(value))
            return button

        self.zoom_label = heading("Application Zoom")
        row = QHBoxLayout()
        self.zoom_out = zoom_button("−", "Zoom Out", -10, "Ctrl+-")
        self.zoom_reset = zoom_button("Reset Zoom", "Reset Zoom", 0, "Ctrl+0")
        self.zoom_in = zoom_button(
            "+", "Zoom In", 10, "Ctrl++", "Ctrl+=", "Ctrl+Shift++"
        )
        row.addWidget(self.zoom_out, 1)
        row.addWidget(self.zoom_reset, 4)
        row.addWidget(self.zoom_in, 1)
        layout.addLayout(row)
        separator()

        self.font_label = heading("Editor Font Size")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("Editor Font Size (pixels)")
        self.slider.setRange(12, 28)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(1)
        self.slider.setTracking(True)
        self.slider.setEnabled(False)
        self.slider.valueChanged.connect(self.select_font)
        self.slider.sliderPressed.connect(self.save_timer.stop)
        self.slider.sliderReleased.connect(self.flush)
        layout.addWidget(self.slider)
        scale = QHBoxLayout()
        for text in ("12 px", "20 px", "28 px"):
            if scale.count():
                scale.addStretch()
            scale.addWidget(QLabel(text))
        layout.addLayout(scale)
        self.font_reset = QPushButton("Reset to Theme Default")
        self.font_reset.setAccessibleName("Reset Editor Font Size to Theme Default")
        self.font_reset.clicked.connect(lambda: self.reset_font())
        layout.addWidget(self.font_reset)
        separator()
        self.reset_all = QPushButton("Reset All Display Settings")
        self.reset_all.clicked.connect(lambda: self.reset_font(all_settings=True))
        layout.addWidget(self.reset_all)

        # Interact with the controls without triggering a dismissing menu action.
        item = QWidgetAction(self.menu)
        item.setDefaultWidget(panel)
        self.menu.addAction(item)

    def show_size(self, size):
        from PySide6.QtCore import QSignalBlocker

        with QSignalBlocker(self.slider):
            self.slider.setValue(size)
        self.slider.setEnabled(True)
        self.font_label.setText(f"{size} px")

    def labels(self):
        self.zoom_label.setText(f"{self.prefs.zoom}%")
        self.zoom_in.setEnabled(self.prefs.zoom < 150)
        self.zoom_out.setEnabled(self.prefs.zoom > 80)
        if self.prefs.font is not None:
            self.show_size(self.prefs.font)
        elif not self.slider.isEnabled():
            self.font_label.setText("…")

    def invalidate_theme(self):
        self.font_generation += 1
        if self.prefs.font is None:
            self.slider.setEnabled(False)
            self.labels()

    def finish_interaction(self):
        # Escape or deactivation can hide a slider before mouse release.
        self.slider.setRepeatAction(self.slider.SliderAction.SliderNoAction)
        self.slider.setSliderDown(False)
        self.flush()

    def shutdown(self):
        self.closed = True
        self.finish_interaction()

    def loaded(self, success):
        if success and not self.closed:
            self.window.view.setZoomFactor(self.prefs.zoom / 100)
            self.apply_font()
            if self.menu.isVisible():
                self.refresh_default()

    def apply_zoom(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QFont
        from PySide6.QtWidgets import QApplication

        factor = self.prefs.zoom / 100
        font = QFont(self.baseline)
        if font.pointSizeF() > 0:
            font.setPointSizeF(self.baseline.pointSizeF() * factor)
        else:
            font.setPixelSize(max(1, round(self.baseline.pixelSize() * factor)))
        QApplication.setFont(font)
        self.window.view.setZoomFactor(factor)
        if self.menu.isVisible():
            QTimer.singleShot(0, self.menu, self.menu.fit_to_screen)

    def apply_font(self):
        from PySide6.QtWebEngineCore import QWebEngineScript

        # Only a bounded integer crosses into the isolated script world.
        size = self.prefs.font
        value = f"{size}px" if size else ""
        self.window.page.runJavaScript(
            f"document.documentElement.style.setProperty('--cyrnava-editor-size','{value}')",
            QWebEngineScript.ScriptWorldId.ApplicationWorld.value,
        )

    def refresh_default(self):
        from PySide6.QtWebEngineCore import QWebEngineScript

        if self.prefs.font is not None or self.closed:
            return
        # Theme lookup only initializes the control. It never persists a default.
        self.invalidate_theme()
        generation = self.font_generation
        workspace = self.profile.selection

        def received(size):
            if (
                not self.closed
                and generation == self.font_generation
                and workspace == self.profile.selection
                and size in (16, 18)
            ):
                self.show_size(int(size))

        self.window.page.runJavaScript(
            "parseInt(getComputedStyle(document.documentElement)"
            ".getPropertyValue('--editor-default'), 10)",
            QWebEngineScript.ScriptWorldId.ApplicationWorld.value,
            received,
        )

    def reset_font(self, *, all_settings=False):
        self.change(Preferences() if all_settings else replace(self.prefs, font=None))
        self.refresh_default()

    def select_font(self, size):
        self.change(replace(self.prefs, font=size), defer=True)

    def zoom(self, step):
        value = max(80, min(150, self.prefs.zoom + step)) if step else 100
        self.change(replace(self.prefs, zoom=value))

    def change(self, prefs, *, defer=False):
        if self.closed:
            return
        previous = self.prefs
        self.prefs = prefs
        if prefs.zoom != previous.zoom:
            self.apply_zoom()
        if prefs.font != previous.font:
            self.font_generation += 1
            self.apply_font()
        self.labels()
        if prefs != previous:
            self.dirty = True
        if defer:
            if not self.slider.isSliderDown():
                self.save_timer.start()
        else:
            self.flush()

    def flush(self):
        self.save_timer.stop()
        if not self.dirty:
            return
        try:
            self.profile.write_settings(
                "display.json", {"version": 1, **asdict(self.prefs)}
            )
            self.dirty = False
        except (OSError, ValueError):
            self.window.statusBar().showMessage(
                "Display settings could not be saved for restart.", 6000
            )
