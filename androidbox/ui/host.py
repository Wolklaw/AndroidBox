from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QComboBox, QFileDialog, QLineEdit

from ..i18n import N_, _
from .files import FileBrowser
from .widgets import Modal, label, row

PLACES = {
    N_("New York"): (40.7128, -74.0060),
    N_("San Francisco"): (37.7749, -122.4194),
    N_("Toronto"): (43.6532, -79.3832),
    N_("London"): (51.5074, -0.1278),
    N_("Paris"): (48.8566, 2.3522),
    N_("Berlin"): (52.5200, 13.4050),
    N_("Tokyo"): (35.6762, 139.6503),
    N_("Seoul"): (37.5665, 126.9780),
    N_("Sydney"): (-33.8688, 151.2093),
    N_("São Paulo"): (-23.5505, -46.6333),
}

# Where each kind of file picker opens the first time, before it has a folder of its own to remember
DOWNLOADS = QStandardPaths.StandardLocation.DownloadLocation
DOCUMENTS = QStandardPaths.StandardLocation.DocumentsLocation
FIRST_FOLDERS = {"apps": DOWNLOADS, "files": DOWNLOADS, "pulls": DOWNLOADS}


def documents():
    return Path(QStandardPaths.writableLocation(DOCUMENTS))


class ScreenActions:
    popped = False

    def folder_for(self, kind, name=""):
        """The folder a file picker of this kind used last, or a sensible first one, with a file name if given"""
        saved = self.prefs["folders"].get(kind) if isinstance(self.prefs["folders"], dict) else None
        if saved and Path(saved).is_dir():
            folder = Path(saved)
        else:
            folder = Path(QStandardPaths.writableLocation(FIRST_FOLDERS.get(kind, DOCUMENTS)))
        return str(folder / name) if name else str(folder)

    def remember_folder(self, kind, chosen):
        """Remembers the folder of a picked file, or a picked folder itself, for the next picker of this kind"""
        if not chosen:
            return
        chosen = Path(chosen[0] if isinstance(chosen, list) else chosen)
        folder = str(chosen if chosen.is_dir() else chosen.parent)
        folders = self.prefs["folders"] if isinstance(self.prefs["folders"], dict) else {}
        if folders.get(kind) != folder:
            self.set_pref("folders", {**folders, kind: folder})

    def install_shortcuts(self):
        for keys, action in (("F11", self.toggle_fullscreen), ("Ctrl+Shift+S", self.screenshot),
                             ("Ctrl+Shift+R", self.toggle_video), ("Ctrl+Shift+K", self.toggle_game_controls),
                             ("Ctrl+Shift+E", self.edit_controls), ("Ctrl+Shift+M", self.toggle_macro),
                             ("Ctrl+Shift+O", self.rotate), ("Ctrl+Shift+W", self.toggle_popout),
                             ("Ctrl+K", self.open_palette), ("Ctrl+I", self.toggle_inspector)):
            QShortcut(QKeySequence(keys), self, action)

    def live(self):
        controller = self.active()
        return controller if controller and controller.on else None

    def refresh_tools(self):
        self.screen.tools.refresh(self.active(), self.prefs, self.screen.phone.editing)
        self.screen.refresh_inspector(self.active())

    def volume_up(self):
        if self.live():
            self.live().change_volume("AudioVolumeUp")

    def volume_down(self):
        if self.live():
            self.live().change_volume("AudioVolumeDown")

    def show_volume(self):
        if self.live():
            self.live().refresh_volume(announce=True)

    def toggle_inspector(self):
        self.set_pref("inspector", not self.prefs["inspector"])

    def send_key(self, key):
        if self.live():
            self.live().key(key)

    def rotate(self):
        if self.live():
            self.live().rotate()

    def shake(self):
        if self.live() and self.live().instance.real:
            self.toast(_("Androidbox can't shake a real phone"), "text")
        elif self.live():
            self.live().shake()
            self.toast(_("Shaking the device"))

    def screenshot(self):
        if self.live():
            self.live().screenshot()

    def toggle_video(self):
        if self.active():
            self.active().toggle_video()
        self.refresh_tools()

    def toggle_macro(self):
        if self.live():
            self.live().toggle_macro()
        self.refresh_tools()

    def record_macro(self):
        if not self.live():
            self.toast(_("Start Android first"))
            return
        self.show_screen()
        if not self.live().recording_macro:
            self.live().toggle_macro()
        self.refresh_tools()

    def toggle_eco(self):
        controller = self.active()
        if controller:
            controller.set_eco(not controller.instance.eco)
            self.toast(_("Eco mode on: fewer frames, lower CPU use") if controller.instance.eco
                       else _("Eco mode off"))
        self.refresh_tools()

    def toggle_sync(self):
        self.set_pref("sync_input", not self.prefs["sync_input"])
        self.toast(_("Input now goes to every running instance") if self.prefs["sync_input"]
                   else _("Input sync off"))

    def toggle_mute(self):
        controller = self.active()
        if controller:
            controller.set_muted(not controller.instance.muted)
            self.toast(_("{name} is muted").format(name=controller.instance.name) if controller.instance.muted
                       else _("Sound is back on"))
        self.refresh_tools()

    def toggle_pin(self):
        self.set_pref("always_on_top", not self.prefs["always_on_top"])
        self.toast(_("Androidbox stays on top") if self.prefs["always_on_top"]
                   else _("Androidbox no longer stays on top"))

    def pull_files(self):
        controller = self.live()
        if controller:
            FileBrowser(self.dialog_parent(), controller, self.toast).open()
        else:
            self.toast(_("Start Android first"))

    def check_now(self):
        self.check_for_updates(manual=True)

    def toggle_game_controls(self):
        self.set_pref("game_controls", not self.prefs["game_controls"])
        self.toast(_("Game controls on") if self.prefs["game_controls"] else _("Game controls off"))

    def edit_controls(self):
        self.show_screen()
        phone = self.screen.phone
        if phone.editing:
            phone.finish_editing()
        else:
            phone.start_editing()
        self.refresh_tools()

    def choose_apps(self):
        files, _filter = QFileDialog.getOpenFileNames(self, _("Install apps"), self.folder_for("apps"),
                                                      _("Android apps (*.apk *.apks *.xapk *.apkm);;All files (*.*)"))
        self.remember_folder("apps", files)
        self.open_picked(files)

    def choose_files(self):
        files, _filter = QFileDialog.getOpenFileNames(self, _("Add files to Downloads"), self.folder_for("files"),
                                                      _("All files (*.*)"))
        self.remember_folder("files", files)
        self.open_picked(files)

    def open_picked(self, files):
        if not files:
            return
        if self.active():
            self.active().open_files(files)
        else:
            self.toast(_("Choose an instance first, then add the files again"), "bad")

    def choose_location(self):
        controller = self.live()
        if not controller:
            return
        if controller.instance.real:
            self.toast(_("Your phone uses its own GPS, so Androidbox can't set its location"), "text")
            return
        modal = Modal(self.dialog_parent(), _("Set location"), _("Apps will see this as the device's GPS position."))
        place = QComboBox()
        place.addItem(_("Custom"), None)
        for name, spot in PLACES.items():
            place.addItem(_(name), spot)
        latitude = QLineEdit("40.7128")
        longitude = QLineEdit("-74.0060")

        def pick_place():
            spot = place.currentData()
            if spot:
                latitude.setText(str(spot[0]))
                longitude.setText(str(spot[1]))

        def apply():
            try:
                lat, lng = float(latitude.text()), float(longitude.text())
            except ValueError:
                self.toast(_("Enter numbers like 40.7128 and -74.0060"), "bad")
                return False
            if not (-90 <= lat <= 90 and -180 <= lng <= 180):
                self.toast(_("That spot is off the map"), "bad")
                return False
            controller.locate(lat, lng)

        place.currentIndexChanged.connect(pick_place)
        modal.add(label(_("Place"), "Section"))
        modal.add(place)
        modal.add(label(_("Latitude and longitude"), "Section"))
        modal.add(row(latitude, longitude))
        modal.cancel()
        modal.action(_("Set location"), apply)
        modal.open()
