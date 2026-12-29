import gettext
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import translations  # noqa: E402
from androidbox import i18n  # noqa: E402


class TestI18n(unittest.TestCase):
    def tearDown(self):
        i18n.use("en")

    def test_defaults_to_english(self):
        i18n.use("en")
        self.assertEqual(i18n.current(), "en")
        self.assertEqual(i18n._("Settings"), "Settings")
        self.assertEqual(i18n.ngettext("{count} app", "{count} apps", 1).format(count=1), "1 app")
        self.assertEqual(i18n.ngettext("{count} app", "{count} apps", 2).format(count=2), "2 apps")

    def test_rows_wrap_instead_of_overflowing(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QPushButton
        from androidbox.ui.widgets import row

        app = QApplication.instance() or QApplication([])
        first, second, third = (QPushButton("A rather long button name") for _ in range(3))
        line = row(first, None, second, third)
        width = first.sizeHint().width() * 2 + 20
        line.resize(width, 200)
        line.show()
        app.processEvents()
        # The third one goes onto a second line, and the row asks for the height of both
        self.assertEqual(first.y(), second.y())
        self.assertGreater(third.y(), second.y())
        self.assertLessEqual(second.geometry().right(), width)
        self.assertGreaterEqual(line.minimumHeight(), first.sizeHint().height() * 2)
        line.close()

    def test_language_discovery_and_names(self):
        codes = i18n.available()
        self.assertIn("en", codes)
        self.assertIn("fr", codes)
        self.assertIn("it", codes)
        labels = dict((value, label) for label, value in i18n.choices())
        self.assertEqual(labels["en"], "English")
        self.assertEqual(labels["fr"], "Français")
        self.assertEqual(labels["it"], "Italiano")
        self.assertIn(i18n.SYSTEM, labels)

    def test_unknown_language_falls_back_to_english(self):
        self.assertEqual(i18n.use("xx_UNKNOWN"), "en")
        self.assertEqual(i18n.current(), "en")
        self.assertEqual(i18n._("Settings"), "Settings")
        self.assertEqual(i18n.resolve("de-DE"), "en")

    def test_system_language_resolution(self):
        with mock.patch.dict(os.environ, {"LANGUAGE": "", "LC_ALL": "fr_FR.UTF-8", "LC_MESSAGES": "", "LANG": ""}), \
                mock.patch.object(i18n, "_candidate_system_tags", return_value=["fr_FR.UTF-8"]):
            self.assertEqual(i18n.resolve("system"), "fr")
        with mock.patch.object(i18n, "_candidate_system_tags", return_value=["fr-CA"]):
            self.assertEqual(i18n.resolve("system"), "fr")
        with mock.patch.object(i18n, "_candidate_system_tags", return_value=["ja_JP.UTF-8"]):
            self.assertEqual(i18n.resolve("system"), "en")

    def test_french_catalog_runtime_and_plurals(self):
        self.assertEqual(i18n.use("fr"), "fr")
        self.assertEqual(i18n.current(), "fr")
        self.assertEqual(i18n._("Settings"), "Paramètres")
        self.assertEqual(i18n._("Interface language"), "Langue de l'interface")
        self.assertEqual(i18n.ngettext("{count} app", "{count} apps", 0).format(count=0), "0 appli")
        self.assertEqual(i18n.ngettext("{count} app", "{count} apps", 1).format(count=1), "1 appli")
        self.assertEqual(i18n.ngettext("{count} app", "{count} apps", 2).format(count=2), "2 applis")

    def test_qt_translator_loads_for_french(self):
        try:
            from PySide6.QtCore import QCoreApplication
        except ImportError:
            self.skipTest("Qt isn't installed")
        app = QCoreApplication.instance() or QCoreApplication([])
        translator = i18n.install_qt_translator(app, "fr")
        try:
            self.assertIsNotNone(translator)
            self.assertFalse(translator.isEmpty())
        finally:
            i18n.install_qt_translator(app, "en")


class TestCatalogs(unittest.TestCase):
    def test_template_matches_source_and_no_fstrings(self):
        source_entries, errors = translations.extract_from_source()
        self.assertEqual(errors, [])
        self.assertTrue(translations.TEMPLATE.is_file(), "Missing androidbox.pot")
        _, tmpl_entries = translations.parse_po(translations.TEMPLATE)
        source_keys = {entry.key for entry in source_entries}
        tmpl_keys = {entry.key for entry in tmpl_entries}
        self.assertEqual(source_keys - tmpl_keys, set(), "Template is missing source strings; run extract")
        self.assertEqual(tmpl_keys - source_keys, set(), "Template has stale strings; run extract")

    def test_catalogs_valid_and_french_complete(self):
        _, tmpl_entries = translations.parse_po(translations.TEMPLATE)
        tmpl_keys = {entry.key for entry in tmpl_entries}
        catalogs = translations.catalog_paths()
        self.assertTrue(any(path.parent.parent.name == "fr" for path in catalogs))
        for path in catalogs:
            errors, _warnings, stats = translations.validate_catalog(path, tmpl_keys)
            self.assertEqual(errors, [], f"Catalog errors for {stats['lang']}: {errors}")
            if stats["lang"] == "fr":
                self.assertEqual(stats["translated"], stats["total"])
                self.assertEqual(stats["untranslated"], [])
                self.assertEqual(stats["fuzzy"], [])

    def test_mo_matches_po_and_loads_with_stdlib_gettext(self):
        for po_path in translations.catalog_paths():
            header, entries = translations.parse_po(po_path)
            mo_path = po_path.with_suffix(".mo")
            self.assertTrue(mo_path.is_file(), f"Missing {mo_path}")
            expected = translations.compile_mo_bytes(header, entries)
            self.assertEqual(mo_path.read_bytes(), expected, f"{mo_path} is out of date")
            loaded = gettext.GNUTranslations(io.BytesIO(mo_path.read_bytes()))
            self.assertTrue(loaded._catalog)
            if shutil.which("msgfmt"):
                with tempfile.TemporaryDirectory() as tmp:
                    ref_mo = Path(tmp) / "ref.mo"
                    subprocess.run(["msgfmt", "-o", str(ref_mo), str(po_path)], check=True)
                    ref_loaded = gettext.GNUTranslations(io.BytesIO(ref_mo.read_bytes()))
                    self.assertEqual(loaded._catalog, ref_loaded._catalog)


if __name__ == "__main__":
    unittest.main()
