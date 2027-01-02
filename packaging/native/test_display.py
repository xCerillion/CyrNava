"""Display-only actions with native menus, synthetic profiles and no browser network."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desktop.native.display import Display, Preferences
from desktop.native.storage import Profile


class SettingsTests(unittest.TestCase):
    def test_defaults_and_corruption(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(Preferences.load(root), Preferences())
            for data in (
                b"{",
                b"[]",
                b"\xff",
                b'{"version":2,"zoom":80}',
                b'{"version":1,"zoom":81,"font":29}',
                b'{"version":1,"zoom":80.0,"font":true}',
            ):
                (root / "display.json").write_bytes(data)
                self.assertEqual(Preferences.load(root), Preferences())

    def test_preference_size_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "display.json"
            valid = b'{"version":1,"zoom":130,"font":23}'
            for data in (valid, valid.ljust(1024)):
                path.write_bytes(data)
                self.assertEqual(Preferences.load(root), Preferences(130, 23))
            for data in (valid.ljust(1025), valid.ljust(1024) + b"junk", b"{" * 2048):
                with self.subTest(length=len(data)):
                    path.write_bytes(data)
                    self.assertEqual(Preferences.load(root), Preferences())

    def test_invalid_preference_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for fields in (
                {"zoom": 95},
                {"font": 29},
                {"font": False},
                {"zoom": "120"},
                {"font": 12.5},
                {"version": True},
            ):
                with self.subTest(fields=fields):
                    value = {"version": 1, "zoom": 120, "font": 21, **fields}
                    (root / "display.json").write_text(json.dumps(value))
                    self.assertEqual(Preferences.load(root), Preferences())

    def test_interrupted_longer_staging_file(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Profile(Path(directory))
            try:
                (profile.root / ".display.json.new").write_bytes(
                    b'{"version": 1, "zoom": 100, "font": null}'
                )
                profile.write_settings(
                    "display.json", {"version": 1, "zoom": 80, "font": 12}
                )
                self.assertEqual(Preferences.load(profile.root), Preferences(80, 12))
            finally:
                profile.close()

    def test_shared_across_workspace_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = Profile(root)
            try:
                profile.remember_port(18222)
                profile.write_settings(
                    "display.json", {"version": 1, "zoom": 150, "font": 28}
                )
                profile.select_paths("workspaces/" + "a" * 32)
                self.assertEqual(Preferences.load(profile.root), Preferences(150, 28))
                self.assertEqual((root / "display.json").stat().st_mode & 0o777, 0o600)
                with (
                    patch("os.replace", side_effect=OSError),
                    self.assertRaises(OSError),
                ):
                    profile.write_settings("display.json", {})
            finally:
                profile.close()
            profile = Profile(root)
            try:
                self.assertEqual(profile.port, 18222)
                self.assertEqual(Preferences.load(root), Preferences(150, 28))
                self.assertNotIn("font", json.loads(profile.config.read_text()))
            finally:
                profile.close()


class NativeDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except ModuleNotFoundError:
            raise unittest.SkipTest("Use native Qt environment") from None
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from PySide6.QtWidgets import QLineEdit, QMainWindow

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = Profile(Path(temp.name))
        self.addCleanup(self.profile.close)
        self.window = QMainWindow()
        self.window.drive = None
        self.addCleanup(self.app.setFont, self.app.font())
        self.addCleanup(self.window.close)
        self.window.page = Mock()
        self.window.view = Mock()
        self.window.setCentralWidget(QLineEdit())
        self.display = Display(self.window, self.profile)
        self.addCleanup(self.display.shutdown)
        self.addCleanup(self.display.menu.close)
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()

    def test_shortcuts_and_bounds(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        d = self.display
        for key, target in [
            (Qt.Key.Key_Equal, 110),
            (Qt.Key.Key_Plus, 120),
            (Qt.Key.Key_Minus, 110),
            (Qt.Key.Key_0, 100),
        ]:
            QTest.keyClick(
                self.window.centralWidget(), key, Qt.KeyboardModifier.ControlModifier
            )
            self.assertEqual(d.prefs.zoom, target)
        for _ in range(7):
            d.zoom_in.click()
        self.assertEqual(d.prefs.zoom, 150)
        self.assertFalse(d.zoom_in.isEnabled())
        self.assertAlmostEqual(
            self.app.font().pointSizeF(), d.baseline.pointSizeF() * 1.5
        )
        for _ in range(9):
            d.zoom_out.click()
        self.assertEqual(d.prefs.zoom, 80)
        self.assertFalse(d.zoom_out.isEnabled())
        d.reset_all.click()
        self.assertEqual(self.app.font().pointSizeF(), d.baseline.pointSizeF())
        self.assertEqual(Preferences.load(self.profile.root), Preferences())

    def open_menu(self, default=18):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        d = self.display
        bar = self.window.menuBar()
        self.window.resize(900, 700)
        for _ in range(100):
            QTest.qWait(10)
            if bar.height() == bar.sizeHint().height():
                break
        self.assertEqual(bar.height(), bar.sizeHint().height())
        QTest.mouseClick(
            bar,
            Qt.MouseButton.LeftButton,
            pos=bar.actionGeometry(d.menu.menuAction()).center(),
        )
        self.app.processEvents()
        self.assertTrue(d.menu.isVisible())
        if d.prefs.font is None and default is not None:
            self.theme_callback()(default)
        return d

    def theme_callback(self):
        return self.window.page.runJavaScript.call_args.args[2]

    def click(self, button):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        self.assertTrue(button.isVisible() and button.isEnabled())
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        QTest.qWait(25)
        self.assertTrue(self.display.menu.isVisible())

    def test_all_controls_keep_menu_open(self):
        d = self.open_menu()
        self.assertEqual(d.font_label.text(), "18 px")
        self.click(d.zoom_in)
        self.assertEqual(d.zoom_label.text(), "110%")
        self.click(d.zoom_out)
        self.assertEqual(d.prefs.zoom, 100)
        self.click(d.slider)
        self.assertEqual(d.prefs.font, 19)
        self.click(d.zoom_in)
        self.click(d.zoom_reset)
        self.assertEqual(d.prefs, Preferences(100, 19))
        self.click(d.zoom_in)
        self.click(d.font_reset)
        self.theme_callback()(16)
        self.assertEqual(d.prefs, Preferences(110, None))
        self.assertEqual(d.slider.value(), 16)
        d.slider.setValue(23)
        self.click(d.reset_all)
        self.theme_callback()(18)
        self.assertEqual(d.prefs, Preferences())
        self.assertEqual(d.slider.value(), 18)
        self.assertEqual(Preferences.load(self.profile.root), Preferences())

    def test_escape_outside_view_and_window_dismissal(self):
        from PySide6.QtCore import QEvent, QPoint, Qt
        from PySide6.QtTest import QTest

        d = self.open_menu()
        d.slider.setFocus()
        QTest.keyClick(d.slider, Qt.Key.Key_Escape)
        self.assertFalse(d.menu.isVisible())
        self.open_menu()
        QTest.mouseClick(d.menu, Qt.MouseButton.LeftButton, pos=QPoint(-10, -10))
        self.assertFalse(d.menu.isVisible())
        self.open_menu()
        bar = self.window.menuBar()
        QTest.mouseClick(
            bar,
            Qt.MouseButton.LeftButton,
            pos=bar.actionGeometry(d.menu.menuAction()).center(),
        )
        self.assertFalse(d.menu.isVisible())
        self.open_menu()
        self.app.sendEvent(self.window, QEvent(QEvent.Type.WindowDeactivate))
        self.assertFalse(d.menu.isVisible())
        self.open_menu()
        self.window.close()
        self.app.processEvents()
        self.assertFalse(d.menu.isVisible())

    def test_keyboard_focus_steps_limits_and_popup_shortcut(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        d = self.open_menu(16)
        QTest.keyClick(d.menu, Qt.Key.Key_Tab)
        self.assertTrue(d.zoom_out.hasFocus())
        for _ in range(3):
            QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Tab)
        self.assertTrue(d.slider.hasFocus())
        for key, size in [
            (Qt.Key.Key_Right, 17),
            (Qt.Key.Key_Right, 18),
            (Qt.Key.Key_Left, 17),
            (Qt.Key.Key_Home, 12),
            (Qt.Key.Key_Left, 12),
            (Qt.Key.Key_End, 28),
            (Qt.Key.Key_Right, 28),
        ]:
            QTest.keyClick(d.slider, key)
            self.assertEqual(d.prefs.font, size)
            self.assertEqual(d.font_label.text(), f"{size} px")
            self.assertTrue(d.menu.isVisible())
        QTest.keyClick(d.slider, Qt.Key.Key_Equal, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(d.prefs, Preferences(110, 28))
        QTest.keyClick(d.slider, Qt.Key.Key_Return)
        self.assertTrue(d.menu.isVisible())
        d.zoom_reset.setFocus()
        QTest.keyClick(d.zoom_reset, Qt.Key.Key_Return)
        self.assertEqual(d.prefs, Preferences(100, 28))
        self.assertTrue(d.menu.isVisible())

    def test_visible_menu_reset_at_combined_limits(self):
        d = self.display
        for prefs in (Preferences(80, 12), Preferences(150, 28)):
            d.change(prefs)
            self.open_menu()
            self.assertEqual(d.slider.value(), prefs.font)
            self.assertEqual(d.font_label.text(), f"{prefs.font} px")
            self.assertTrue(
                d.menu.screen().availableGeometry().contains(d.menu.geometry())
            )
            for widget in (d.reset_all, d.slider, d.font_reset, d.zoom_in):
                self.assertTrue(
                    d.menu.rect().contains(
                        widget.mapTo(d.menu, widget.rect().bottomRight())
                    )
                )
            self.click(d.reset_all)
            self.assertEqual(d.prefs, Preferences())
            d.menu.close()

    def test_escape_mid_drag_stops_tracking_and_reopens(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QStyle, QStyleOptionSlider

        d = self.open_menu()
        slider = d.slider
        option = QStyleOptionSlider()
        slider.initStyleOption(option)
        pos = (
            slider.style()
            .subControlRect(
                QStyle.ComplexControl.CC_Slider,
                option,
                QStyle.SubControl.SC_SliderHandle,
                slider,
            )
            .center()
        )
        QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=pos)
        pos.setX(slider.width() // 2)
        QTest.mouseMove(slider, pos)
        self.assertTrue(slider.isSliderDown())
        self.assertEqual(d.prefs.font, 20)
        QTest.keyClick(slider, Qt.Key.Key_Escape)
        self.assertFalse(d.menu.isVisible())
        self.assertFalse(slider.isSliderDown())
        self.assertEqual(Preferences.load(self.profile.root), Preferences(100, 20))
        self.open_menu()
        QTest.keyClick(slider, Qt.Key.Key_Right)
        QTest.qWait(400)
        self.assertEqual(Preferences.load(self.profile.root), Preferences(100, 21))
        QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=pos)

    def test_deactivate_during_track_press_stops_repeat(self):
        from PySide6.QtCore import QEvent, QPoint, Qt
        from PySide6.QtTest import QTest

        d = self.open_menu()
        pos = QPoint(d.slider.width() - 1, d.slider.height() // 2)
        QTest.mousePress(d.slider, Qt.MouseButton.LeftButton, pos=pos)
        self.assertEqual(d.prefs.font, 19)
        self.app.sendEvent(self.window, QEvent(QEvent.Type.WindowDeactivate))
        self.assertFalse(d.menu.isVisible())
        QTest.qWait(800)
        self.assertEqual(d.prefs.font, 19)
        self.assertEqual(Preferences.load(self.profile.root), Preferences(100, 19))
        QTest.mouseRelease(d.slider, Qt.MouseButton.LeftButton, pos=pos)

    def test_failed_deferred_write_retries_latest_on_hide(self):
        from PySide6.QtTest import QTest

        d = self.open_menu()
        with patch.object(self.profile, "write_settings", side_effect=OSError):
            d.slider.setValue(23)
            QTest.qWait(400)
            self.assertIn(
                "could not be saved", self.window.statusBar().currentMessage()
            )
            self.assertFalse((self.profile.root / "display.json").exists())
        d.slider.setValue(25)
        d.menu.close()
        self.assertEqual(Preferences.load(self.profile.root), Preferences(100, 25))

    def test_growing_menu_stays_inside_screen(self):
        from PySide6.QtCore import QPoint

        d = self.display
        area = self.window.screen().availableGeometry()
        d.menu.popup(area.bottomRight() - QPoint(45, 45))
        self.app.processEvents()
        for _ in range(5):
            self.click(d.zoom_in)
            self.assertTrue(area.contains(d.menu.geometry()))
            corner = d.reset_all.mapTo(d.menu, d.reset_all.rect().bottomRight())
            self.assertTrue(d.menu.rect().contains(corner))
        self.assertEqual(d.prefs.zoom, 150)
        self.click(d.reset_all)
        self.assertEqual(d.prefs, Preferences())

    def test_drag_updates_immediately_and_saves_once(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QStyle, QStyleOptionSlider

        d = self.open_menu()
        slider = d.slider
        self.assertEqual(
            (slider.minimum(), slider.maximum(), slider.singleStep()), (12, 28, 1)
        )
        option = QStyleOptionSlider()
        slider.initStyleOption(option)
        handle = slider.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            option,
            QStyle.SubControl.SC_SliderHandle,
            slider,
        )
        js = self.window.page.runJavaScript
        js.reset_mock()
        with patch.object(
            self.profile, "write_settings", wraps=self.profile.write_settings
        ) as save:
            pos = handle.center()
            QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=pos)
            self.assertTrue(slider.isSliderDown())
            for x, expected in (
                (1, 12),
                (slider.width() // 2, 20),
                (slider.width() - 1, 28),
            ):
                pos.setX(x)
                QTest.mouseMove(slider, pos)
                self.assertTrue(d.menu.isVisible())
                self.assertEqual(d.prefs, Preferences(100, expected))
                self.assertEqual(d.font_label.text(), f"{expected} px")
                self.assertIn(f"{expected}px", js.call_args.args[0])
            self.assertEqual(js.call_count, 3)
            QTest.qWait(300)
            save.assert_not_called()
            QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=pos)
            self.assertTrue(d.menu.isVisible())
            save.assert_called_once()
            self.assertEqual(Preferences.load(self.profile.root), Preferences(100, 28))

    def test_rapid_steps_are_debounced_and_close_flushes(self):
        from PySide6.QtTest import QTest

        d = self.open_menu()
        with patch.object(
            self.profile, "write_settings", wraps=self.profile.write_settings
        ) as save:
            for px in (21, 23, 16, 28, 12, 19):
                d.slider.setValue(px)
            save.assert_not_called()
            QTest.qWait(400)
            save.assert_called_once()
            self.assertEqual(Preferences.load(self.profile.root), Preferences(100, 19))
            d.slider.setValue(20)
            d.menu.close()
            self.assertEqual(save.call_count, 2)
            self.assertEqual(Preferences.load(self.profile.root), Preferences(100, 20))
            self.assertFalse(d.save_timer.isActive())

    def test_pending_font_survives_zoom(self):
        d = self.open_menu()
        d.slider.setValue(19)
        d.zoom_in.click()
        self.assertEqual(d.prefs, Preferences(110, 19))
        self.assertEqual(Preferences.load(self.profile.root), d.prefs)

    def test_pending_theme_read_survives_zoom_without_writing_font(self):
        d = self.open_menu(None)
        callback = self.theme_callback()
        d.zoom_in.click()
        callback(16)
        self.assertEqual(d.slider.value(), 16)
        self.assertEqual(d.prefs, Preferences(110, None))
        self.assertEqual(Preferences.load(self.profile.root), d.prefs)

    def test_resets_supersede_pending_font_and_theme_reads(self):
        d = self.open_menu(None)
        for button in (d.font_reset, d.reset_all):
            old = self.theme_callback()
            button.click()
            self.theme_callback()(16)
            old(18)
            self.assertEqual(d.slider.value(), 16)
            d.slider.setValue(27)
            self.assertTrue(d.save_timer.isActive())
            button.click()
            self.assertFalse(d.save_timer.isActive())
            self.assertEqual(d.prefs, Preferences())
            self.assertEqual(Preferences.load(self.profile.root), Preferences())

    def test_reload_and_stale_callbacks(self):
        d = self.open_menu(None)
        old = self.theme_callback()
        d.invalidate_theme()
        d.loaded(True)
        current = self.theme_callback()
        old(18)
        self.assertFalse(d.slider.isEnabled())
        current(16)
        self.assertEqual(d.slider.value(), 16)
        d.slider.setValue(19)
        d.invalidate_theme()
        d.loaded(True)
        self.assertIn("19px", self.window.page.runJavaScript.call_args.args[0])
        d.menu.close()
        self.open_menu()
        self.assertEqual(d.slider.value(), 19)
        self.assertEqual(Preferences.load(self.profile.root), Preferences(100, 19))

    def test_workspace_switch_rejects_old_theme(self):
        d = self.open_menu(None)
        old = self.theme_callback()
        self.profile.select_paths("workspaces/" + "b" * 32)
        old(18)
        self.assertFalse(d.slider.isEnabled())
        self.assertFalse((self.profile.root / "display.json").exists())
        d.refresh_default()
        self.theme_callback()(16)
        self.assertEqual(d.slider.value(), 16)
        self.assertEqual(d.prefs, Preferences())

    def test_unavailable_theme_allows_retry(self):
        d = self.open_menu(None)
        self.theme_callback()(None)
        self.assertFalse(d.slider.isEnabled())
        d.menu.close()
        self.open_menu(18)
        self.assertEqual(d.slider.value(), 18)
        self.assertTrue(d.slider.isEnabled())
        self.assertFalse((self.profile.root / "display.json").exists())

    def test_shutdown_discards_pending_theme(self):
        d = self.open_menu(None)
        callback = self.theme_callback()
        d.shutdown()
        callback(18)
        self.assertFalse(d.slider.isEnabled())
        self.assertFalse((self.profile.root / "display.json").exists())

    def test_shutdown_flushes_pending_font_once(self):
        d = self.open_menu()
        with patch.object(
            self.profile, "write_settings", wraps=self.profile.write_settings
        ) as save:
            d.slider.setValue(23)
            save.assert_not_called()
            d.shutdown()
            d.shutdown()
            d.menu.close()
            save.assert_called_once()
            self.assertFalse(d.save_timer.isActive())
            self.assertEqual(Preferences.load(self.profile.root), Preferences(100, 23))

    def test_zoom_controls_do_not_consume_editor_modifiers(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        d = self.display
        d.zoom_in.click()
        QTest.keyClick(
            self.window.centralWidget(),
            Qt.Key.Key_0,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
        )
        self.assertEqual(d.prefs.zoom, 110)
        with patch.object(self.profile, "write_settings", side_effect=OSError):
            d.zoom_in.click()
        self.assertIn("could not be saved", self.window.statusBar().currentMessage())
        self.assertEqual(Preferences.load(self.profile.root).zoom, 110)
        self.assertEqual(d.prefs.zoom, 120)

    def test_combined_limits_and_dialog_scroll(self):
        from desktop.native.drive_dialog import show_drive

        self.display.change(Preferences(150, 28))
        self.window.display = self.display
        self.window.view.zoomFactor.return_value = 1.5
        show_drive(self.window, self.profile)
        drive = self.window.drive
        self.addCleanup(drive.close)
        self.assertAlmostEqual(drive.status.font().pointSizeF(), 22.5)
        self.window.page.zoomFactorChanged.connect.call_args.args[0](0.8)
        self.assertAlmostEqual(drive.status.font().pointSizeF(), 12)
        drive.scale_heading(1.5)
        drive.advanced.click()
        self.app.processEvents()
        drive.resize(560, 400)
        self.app.processEvents()
        self.assertLessEqual(drive.height(), 400)
        self.assertGreater(drive.scroll.verticalScrollBar().maximum(), 0)
        self.assertTrue(drive.import_button.isEnabled())
        self.assertFalse(drive.connect_button.isEnabled())
