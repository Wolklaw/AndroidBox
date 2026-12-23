"""Small fixes to starting, moving, installing and the Claude tools: python -m unittest discover tests"""
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("ANDROIDBOX_HOME", tempfile.mkdtemp(prefix="androidbox-test-"))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp(prefix="androidbox-local-"))

from androidbox import claude, emulator, installer, instances, native, paths, relocate  # noqa: E402


def folder(test):
    made = tempfile.TemporaryDirectory()
    test.addCleanup(made.cleanup)
    return Path(made.name)


def patched(test, owner, name, value):
    patch = mock.patch.object(owner, name, value)
    patch.start()
    test.addCleanup(patch.stop)


class StaleLock(unittest.TestCase):
    """A lock left by a crash holds a process id that another program may have been given since"""

    def test_another_programs_process_is_not_taken_for_the_emulator(self):
        lock = folder(self) / "hardware-qemu.ini.lock"
        lock.write_text(str(os.getpid()))
        patched(self, emulator.Emulator, "lock", lock)
        machine = emulator.Emulator(instances.Instance(id="box", name="A", slot=0))
        with mock.patch.object(native, "kill_tree") as kill:
            self.assertFalse(machine.locked())
            machine.wait_for_previous_run()
            machine.kill()
        kill.assert_not_called()
        self.assertFalse(lock.exists())

    def test_emulator_programs_are_recognized(self):
        for name in ("qemu-system-x86_64-headless", "qemu-system-x86_64.exe", "emulator64-x86", "emulator.exe"):
            with mock.patch.object(native, "program_name", return_value=name):
                self.assertTrue(native.is_emulator(1), name)
        with mock.patch.object(native, "program_name", return_value="firefox"):
            self.assertFalse(native.is_emulator(1))
        # A process that can't be looked into is left counting, so a running emulator is never started twice
        with mock.patch.object(native, "program_name", return_value=None):
            self.assertTrue(native.is_emulator(1))


class Moving(unittest.TestCase):
    def test_a_failed_move_back_keeps_the_note_of_where_the_files_are(self):
        root = folder(self)
        source, default = root / "drive" / "Androidbox", root / "local" / "Androidbox"
        (source / "data").mkdir(parents=True)
        (source / "data" / "settings.json").write_text("{}")
        default.mkdir(parents=True)
        (default / "location.txt").write_text(str(source))
        for name, value in (("HOME", source), ("DEFAULT_HOME", default), ("LOCATION", default / "location.txt"),
                            ("CLEANUP", default / "cleanup.txt")):
            patched(self, paths, name, value)
        with mock.patch.object(relocate.shutil, "copymode", side_effect=OSError("disk full")):
            self.assertRaises(OSError, relocate.move, root / "local", lambda done, total: None)
        self.assertEqual((default / "location.txt").read_text(), str(source))
        self.assertEqual([child.name for child in default.iterdir()], ["location.txt"])


class Downloads(unittest.TestCase):
    def test_installing_an_image_leaves_a_downloaded_update(self):
        downloads = folder(self) / "downloads"
        update = downloads / "update" / "setup.exe"
        update.parent.mkdir(parents=True)
        update.write_bytes(b"new version")
        patched(self, paths, "DOWNLOADS", downloads)
        installer.install([], lambda *args: None)
        self.assertTrue(update.exists())


class GameData(unittest.TestCase):
    def test_an_xapk_whose_data_does_not_copy_is_not_reported_installed(self):
        bundle = folder(self) / "game.xapk"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("game.apk", "apk")
            archive.writestr("Android/obb/com.game/main.1.com.game.obb", "data")
        machine = emulator.Emulator(instances.Instance(id="box", name="A", slot=0))

        def adb(*args, **options):
            return (1, "adb: error: No space left on device") if args[0] == "push" else (0, "Success")

        with mock.patch.object(machine, "adb", adb):
            ok, reason = machine.install(bundle)
        self.assertFalse(ok)
        self.assertIn("No space left", reason)


class Names(unittest.TestCase):
    def test_a_name_in_any_script_is_written_on_any_windows(self):
        root = folder(self)
        patched(self, paths, "AVD_HOME", root)
        instance = instances.Instance(id="box", name="گوشی 手机 📱", slot=0)
        real_write, real_read = Path.write_text, Path.read_text

        # What Windows does when no encoding is named
        def write(path, text, encoding=None, **options):
            return real_write(path, text, encoding=encoding or "cp1252", **options)

        def read(path, encoding=None, **options):
            return real_read(path, encoding=encoding or "cp1252", **options)

        with mock.patch.object(Path, "write_text", write), mock.patch.object(Path, "read_text", read):
            instances.write_avd(instance)
            instances.write_avd(instance)
        self.assertIn(f"avd.ini.displayname={instance.name}", (instance.folder / "config.ini").read_text("utf-8"))


class ClaudeTools(unittest.TestCase):
    def test_a_connected_phone_is_reached_by_its_own_address(self):
        saved = [{"id": "phone", "name": "Pixel", "slot": 1, "device": "10.0.0.2:5555"},
                 {"id": "box", "name": "Main", "slot": 0, "device": ""}]
        shipped = (claude.TOOL_TEXT.replace("{CONSOLE_PORTS}", "[5580, 5582]").replace("{ADB_SERVER_PORT}", "5137")
                   .replace("{HOME_LINE}", "HOME = Path('.')"))
        plugin = (ROOT / "plugin" / "server" / "androidbox.py").read_text(encoding="utf-8")
        for source in (shipped, plugin):
            source = source.rsplit("\nmain()", 1)[0]
            helper = {"__name__": "helper", "__file__": "helper.py"}
            exec(compile(source, "helper", "exec"), helper)
            helper["running_ports"] = lambda: {}
            helper["read"] = lambda *args: saved
            self.assertEqual([item["serial"] for item in helper["instances"]()], ["10.0.0.2:5555", "emulator-5580"])


def application():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class Pages(unittest.TestCase):
    """A controller says it changed for things a page doesn't show, such as a volume read or a helper lookup.
    Rebuilding the page then stalls the window, and closes a menu open on it"""

    def setUp(self):
        self.app = application()

    def test_the_apps_page_is_only_rebuilt_when_what_it_shows_changed(self):
        from androidbox.ui import pages
        host = mock.Mock(page="library", prefs={"game_list": False})
        page = pages.LibraryPage(host)
        controller = mock.Mock(on=True, apps=["com.example.one"], running=set(),
                               instance=instances.Instance(id="box", name="A", slot=0))
        page.refresh(controller)
        with mock.patch.object(page, "refresh", wraps=page.refresh) as rebuilt:
            page.catch_up(controller)
            rebuilt.assert_not_called()
            controller.running = {"com.example.one"}
            page.catch_up(controller)
            rebuilt.assert_called_once_with(controller)

    def test_the_instances_page_is_only_rebuilt_when_a_card_would_differ(self):
        from androidbox.ui import pages
        phone = mock.Mock(state="on", instance=instances.Instance(id="phone", name="Pixel", slot=0, device="a:1"))
        page = pages.InstancesPage(mock.Mock(controllers={"phone": phone}))
        page.shown = page.cards()
        with mock.patch.object(page, "refresh") as rebuilt:
            page.catch_up()
            rebuilt.assert_not_called()
            phone.state = "booting"
            page.catch_up()
            rebuilt.assert_called_once_with()


class PoppedOut(unittest.TestCase):
    def test_its_side_panel_and_diagnostics_buttons_reach_the_window(self):
        application()
        from androidbox.ui.popout import PopoutWindow
        main, controller = mock.Mock(), mock.Mock()
        popout = PopoutWindow.__new__(PopoutWindow)
        popout.main = main
        with mock.patch.object(popout, "refresh_tools", create=True):
            for name, arguments in (("save_snapshot", ()), ("load_snapshot", ("s",)), ("delete_snapshot", ("s",)),
                                    ("set_time", ("start_at", "08:00")), ("collect_diagnostics", ())):
                getattr(popout, name)(controller, *arguments)
                getattr(main, name).assert_called_once_with(controller, *arguments)
            popout.set_automation(controller, keep_running="x")
        main.set_automation.assert_called_once_with(controller, keep_running="x")


if __name__ == "__main__":
    unittest.main()
