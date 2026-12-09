"""Catalog coverage and GUI language changes, without downloads or a running Android."""
import ast
import gettext
import json
import os
import string
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("ANDROIDBOX_HOME", tempfile.mkdtemp(prefix="androidbox-i18n-test-"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp(prefix="androidbox-i18n-local-"))

from androidbox import i18n  # noqa: E402


def messages():
    """Static source messages, including labels deliberately left English in data tables."""
    found = {}
    for path in (ROOT / "androidbox").rglob("*.py"):
        if "proto" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "i18n"):
                continue
            kind = node.func.attr
            if kind not in ("t", "mark", "p", "n", "plural_forms"):
                continue
            try:
                source = ast.literal_eval(node.args[1 if kind == "p" else 0])
                plural = ast.literal_eval(node.args[1]) if kind in ("n", "plural_forms") else None
                context = ast.literal_eval(node.args[0]) if kind == "p" else None
            except (ValueError, TypeError):
                continue  # Dynamic labels must be marked where they are defined.
            key = f"{context}\x04{source}" if context else source
            found[key] = (source, plural or found.get(key, (None, None))[1])
    return found


def fields(text):
    return {(name, spec, conversion) for _, name, spec, conversion in string.Formatter().parse(text)
            if name is not None}


class Messages(unittest.TestCase):
    def tearDown(self):
        i18n.use("en")

    def test_system_and_explicit_languages(self):
        for locale in ("ru_RU", "ru-RU", "ru_BY"):
            self.assertEqual(i18n.use("system", locale), "ru")
            self.assertEqual(str(i18n.t("Settings")), "Настройки")
        self.assertEqual(i18n.use("en", "ru_RU"), "en")
        self.assertEqual(str(i18n.t("Settings")), "Settings")
        for locale in ("de_DE", "zz", "", None):
            self.assertEqual(i18n.use("system", locale), "en")
        self.assertEqual(i18n.use("../../ru"), "en")

    def test_missing_and_corrupt_catalogs_fall_back_to_english(self):
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(i18n, "LOCALES", Path(temporary)):
            self.assertEqual(i18n.use("ru"), "en")
            catalog = Path(temporary) / "ru" / "LC_MESSAGES" / "androidbox.mo"
            catalog.parent.mkdir(parents=True)
            for broken in (b"", b"not a catalog", b"\xde\x12\x04\x95" + bytes(8)):
                catalog.write_bytes(broken)
                self.assertEqual(i18n.use("ru"), "en")
                self.assertEqual(str(i18n.t("Settings")), "Settings")

    def test_unknown_message_and_missing_context_use_the_source(self):
        i18n.use("ru")
        self.assertEqual(str(i18n.t("Not in this catalog")), "Not in this catalog")
        self.assertEqual(str(i18n.p("unknown context", "Settings")), "Settings")
        self.assertEqual(str(i18n.p("page tab", "Game controls")), "Управление")
        self.assertEqual(str(i18n.t("Game controls")), "Игровое управление")

    def test_messages_created_before_language_selection_are_reusable(self):
        message = i18n.t("Saved {name} to {name2}").format(name="Mine {1}", name2="Русская папка/a.json")
        english = str(message)
        i18n.use("ru")
        self.assertEqual(str(message), "Mine {1} сохранён в Русская папка/a.json")
        self.assertEqual(i18n.english(message), english)
        i18n.use("en")
        self.assertEqual(str(message), english)

    def test_plural_rules_at_russian_boundaries(self):
        i18n.use("ru")
        for count, noun in ((0, "файлов"), (1, "файл"), (2, "файла"), (5, "файлов"),
                            (11, "файлов"), (14, "файлов"), (21, "файл"), (22, "файла"),
                            (25, "файлов"), (101, "файл"), (111, "файлов")):
            with self.subTest(count=count):
                self.assertEqual(str(i18n.n("{count} file", "{count} files", count)), f"{count} {noun}")
        message = i18n.n("Imported {count} control for {package}",
                         "Imported {count} controls for {package}", 2).format(package="com.example.game")
        self.assertEqual(str(message), "Импортировано 2 элемента управления для com.example.game")

    def test_composed_messages_keep_their_sources(self):
        message = i18n.t(" and ").join([i18n.t("installed {value}").format(
            value=i18n.n("{count} app", "{count} apps", 2)), i18n.t("Settings")]).capitalize()
        english = str(message)
        i18n.use("ru")
        self.assertEqual(str(message), "Установлено: 2 приложения и настройки")
        i18n.use("en")
        self.assertEqual(str(message), english)

    def test_invalid_translated_format_uses_the_english_template(self):
        translation = mock.Mock()
        translation.gettext.return_value = "Ошибка {missing}"
        with mock.patch.object(i18n, "_translation", translation):
            self.assertEqual(str(i18n.t("Saved {name}").format(name="A")), "Saved A")

    def test_markers_do_not_change_model_data(self):
        self.assertIs(type(i18n.mark("Phone")), str)
        from androidbox import instances, keymap, macros
        tables = repr((instances.RESOLUTIONS, instances.GPU_MODES, instances.NETWORK_PROFILES,
                       keymap.TEMPLATES, macros.LOOPS, macros.TIMEOUTS))
        i18n.use("ru")
        self.assertEqual(repr((instances.RESOLUTIONS, instances.GPU_MODES, instances.NETWORK_PROFILES,
                               keymap.TEMPLATES, macros.LOOPS, macros.TIMEOUTS)), tables)
        self.assertIn("Phone", instances.RESOLUTIONS)
        self.assertIn("Shooter", keymap.TEMPLATES)

    def test_catalog_covers_every_marked_source_with_matching_format_fields(self):
        translation = gettext.translation("androidbox", i18n.LOCALES, languages=["ru"])
        source_messages = messages()
        self.assertGreater(len(source_messages), 900)
        for key, (source, plural) in source_messages.items():
            for index in range(3) if plural else (None,):
                lookup = (key, index) if plural else key
                with self.subTest(source=key, plural=index):
                    # A singular call may intentionally share the source of a plural message.
                    translated = translation._catalog.get(lookup, translation._catalog.get((key, 0)))
                    self.assertIsNotNone(translated, "Missing or fuzzy translation")
                    self.assertTrue(translated)
                    self.assertEqual(fields(source), fields(translated))
                    if plural:
                        self.assertEqual(fields(plural), fields(translated))

    def test_staged_package_loads_the_catalog_without_the_checkout(self):
        import shutil
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary) / "Installed copy Программа"
            shutil.copytree(ROOT / "androidbox", stage / "androidbox",
                            ignore=shutil.ignore_patterns("__pycache__"))
            code = ("import sys; sys.path.insert(0, sys.argv[1]); from androidbox import i18n; "
                    "assert i18n.use('ru') == 'ru'; "
                    "assert str(i18n.t('Settings')) == 'Настройки'; print('catalog loaded')")
            result = subprocess.run([sys.executable, "-I", "-c", code, str(stage)], cwd=stage,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "catalog loaded")

    def test_cli_stays_english_and_json_stays_machine_readable(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = {**os.environ, "ANDROIDBOX_HOME": temporary, "LANG": "ru_RU.UTF-8"}
            result = subprocess.run([sys.executable, "-m", "androidbox", "list", "--json"], cwd=ROOT,
                                    env=environment, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), [])


class QtMessages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        from androidbox.ui import localization
        localization.use("en")
        localization.refresh()

    def test_open_widgets_update_without_changing_user_input_or_signals(self):
        from PySide6.QtWidgets import QComboBox, QLineEdit, QMenu, QWidget
        from androidbox.ui import localization
        from androidbox.ui.widgets import Modal, button
        parent = QWidget()
        modal = Modal(parent, i18n.t("Settings"))
        field = modal.add(QLineEdit("Settings {user text}"))
        localization.set_text(field, i18n.t("Search settings"), "setPlaceholderText")
        action = button(i18n.t("Save"))
        modal.add(action)
        combo = modal.add(QComboBox())
        localization.add_item(combo, i18n.t("Graphics card"), "host")
        localization.add_item(combo, i18n.t("Automatic"), "auto")
        combo.setCurrentIndex(1)
        changes = []
        combo.currentIndexChanged.connect(changes.append)
        combo.currentTextChanged.connect(changes.append)
        menu = QMenu(parent)
        clicked = []
        menu_action = localization.add_action(menu, i18n.t("Save"), lambda: clicked.append(True))
        for language, expected in (("ru", "Сохранить"), ("en", "Save"), ("ru", "Сохранить")):
            localization.use(language)
            localization.refresh()
            self.assertEqual(action.text(), expected)
            self.assertEqual(menu_action.text(), expected)
            self.assertEqual(field.text(), "Settings {user text}")
            self.assertEqual(combo.currentData(), "auto")
            self.assertEqual(combo.currentIndex(), 1)
        self.assertEqual(field.placeholderText(), "Поиск настроек")
        self.assertEqual(changes, [])
        menu_action.trigger()
        self.assertEqual(clicked, [True])
        parent.deleteLater()

    def test_replacing_a_bound_text_or_combo_item_removes_the_old_binding(self):
        from PySide6.QtWidgets import QComboBox, QLabel
        from androidbox.ui import localization
        widget = localization.text_widget(QLabel, i18n.t("Settings"))
        localization.set_text(widget, "My Settings")
        combo = QComboBox()
        localization.add_item(combo, i18n.t("Settings"), 1)
        combo.clear()
        localization.add_item(combo, "My Settings", 2)
        localization.use("ru")
        localization.refresh()
        self.assertEqual(widget.text(), "My Settings")
        self.assertEqual(combo.itemText(0), "My Settings")
        widget.deleteLater()
        combo.deleteLater()

    def test_file_browser_items_and_palette_keep_actions(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QListWidget, QListWidgetItem, QWidget
        from androidbox.ui import localization
        from androidbox.ui.palette import Palette
        parent = QWidget()
        listing = QListWidget(parent)
        item = localization.text_widget(QListWidgetItem, i18n.t("This folder is empty"))
        listing.addItem(item)
        actions = [lambda: None, lambda: None]
        palette = Palette(parent, [(i18n.t("Settings"), i18n.t("Page"), actions[0]),
                                   (i18n.t("Network proxy"), i18n.t("Setting"), actions[1])])
        palette.results.setCurrentRow(1)
        localization.use("ru")
        localization.refresh()
        palette.narrow("")
        self.assertEqual(item.text(), "Эта папка пуста")
        self.assertIs(palette.results.currentItem().data(Qt.ItemDataRole.UserRole), actions[1])
        palette.narrow("прокси")
        self.assertEqual(palette.results.count(), 1)
        self.assertIs(palette.results.item(0).data(Qt.ItemDataRole.UserRole), actions[1])
        palette.narrow("proxy")
        self.assertEqual(palette.results.count(), 1, "English aliases should still work")
        parent.deleteLater()

    def test_notifications_resize_and_deleted_widgets_do_not_break_refresh(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QWidget
        from androidbox.ui import localization
        from androidbox.ui.widgets import Toast, button
        parent = QWidget()
        parent.resize(980, 660)
        toast = Toast(parent)
        message = i18n.t("Saved {name} to {name2}").format(name="A", name2="B")
        toast.show_message(message)
        temporary = button(i18n.t("Settings"))
        temporary.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        localization.use("ru")
        localization.refresh()
        self.assertEqual(toast.text(), str(message))
        self.assertGreaterEqual(toast.width(), toast.fontMetrics().horizontalAdvance(toast.text()))
        parent.deleteLater()

    def test_window_switch_retains_controllers_dialog_and_persisted_data(self):
        from PySide6.QtWidgets import QComboBox, QLineEdit
        from androidbox import installer, paths, profiles, settings
        from androidbox.ui import localization
        from androidbox.ui.controller import Controller
        from androidbox.ui.popout import PopoutWindow
        from androidbox.ui.window import MainWindow
        with tempfile.TemporaryDirectory() as temporary, mock.patch.dict(profiles.cache, {}, clear=True):
            home = Path(temporary)
            old = paths.HOME
            patched = {key: home / value.relative_to(old) for key, value in vars(paths).items()
                       if isinstance(value, Path) and value.is_relative_to(old)}
            patched["HOME"] = home
            with mock.patch.multiple(paths, **patched), mock.patch.object(installer, "is_installed", return_value=True), \
                    mock.patch.object(MainWindow, "run"), mock.patch.object(MainWindow, "setup_tray"), \
                    mock.patch.object(MainWindow, "update_hotkeys"), mock.patch.object(Controller, "poll"):
                localization.use("en")
                window = MainWindow()
                window.show()
                controller = window.active()
                controller.bridge = mock.Mock(recording=None)
                controller.phase = "on"
                popout = PopoutWindow(window, controller)
                window.popouts[controller.instance.id] = popout
                # The actual editor remains in place throughout both switches.
                window.show_page("instances")
                language_picker = window.pages["instances"].findChild(QComboBox, "InterfaceLanguage")
                window.show_page("settings")
                field = window.pages["settings"].findChild(QLineEdit)
                field.setText("Unsaved Русский {name}")
                window.new_instance()
                dialog_fields = window.findChildren(QLineEdit)
                before_fields = [(widget, widget.text()) for widget in dialog_fields]
                combos = [widget for widget in window.findChildren(QComboBox) if widget is not language_picker]
                before_combos = [(widget, widget.currentData()) for widget in combos]
                saved_instance = paths.INSTANCES.read_bytes()
                saved_profile = paths.PROFILE_STATE.read_bytes()
                original_controllers = dict(window.controllers)
                for language in ("ru", "en"):
                    language_picker.setCurrentIndex(language_picker.findData(language))
                    self.app.processEvents()
                    self.assertEqual(window.controllers, original_controllers)
                    self.assertIs(window.active(), controller)
                    self.assertEqual(controller.state, "on")
                    self.assertEqual([(widget, widget.text()) for widget in dialog_fields], before_fields)
                    self.assertEqual([(widget, widget.currentData()) for widget in combos], before_combos)
                    self.assertEqual(paths.INSTANCES.read_bytes(), saved_instance)
                    self.assertEqual(paths.PROFILE_STATE.read_bytes(), saved_profile)
                    self.assertEqual(settings.load()["language"], language)
                controller.bridge.assert_not_called()
                self.assertEqual(controller.bridge.method_calls, [])
                window.closing = True
                window.hide()
                popout.hide()
                for widget in window.findChildren(QLineEdit):
                    widget.blockSignals(True)
                window.deleteLater()
                self.app.processEvents()
