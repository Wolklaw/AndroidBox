import posixpath
from pathlib import Path

from PySide6.QtWidgets import QAbstractItemView, QComboBox, QFileDialog, QListWidget, QListWidgetItem, QSizePolicy

from .. import i18n
from . import localization
from .tasks import background
from .widgets import Modal, label, row

ROOT = "/sdcard"
PLACES = [(i18n.t("Internal storage"), ROOT), (i18n.t("Pictures"), f"{ROOT}/Pictures"), (i18n.t("Screenshots"), f"{ROOT}/Pictures/Screenshots"),
          (i18n.t("Camera photos"), f"{ROOT}/DCIM"), (i18n.t("Downloads"), f"{ROOT}/Download"), (i18n.t("Movies"), f"{ROOT}/Movies"),
          (i18n.t("Documents"), f"{ROOT}/Documents")]
UP = ".."


class FileBrowser(Modal):
    """Looks through Android's shared storage and copies what you pick to a folder on the PC"""

    def __init__(self, parent, controller, notify):
        super().__init__(parent, i18n.t("Save files from Android"),
                         i18n.t("Browse Android's storage, then copy files or whole folders to your PC."), width=580)
        self.controller = controller
        self.notify = notify
        self.path = ROOT
        places = QComboBox()
        for name, folder in PLACES:
            localization.add_item(places, name, folder)
        places.activated.connect(lambda _: self.go(places.currentData()))
        self.where = label(ROOT, "Small")
        self.names = QListWidget()
        self.names.setFixedHeight(300)
        self.names.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.names.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.names.itemDoubleClicked.connect(self.enter)
        self.add(row(places, None))
        self.add(self.where)
        self.add(self.names)
        self.add(label(i18n.t("Double-click a folder to open it. Select several files with Ctrl or Shift. With nothing "
                       "selected, Save copies the whole folder you're in."), "Small", wrap=True))
        self.cancel(i18n.t("Close"))
        self.action(i18n.t("Save to PC…"), self.save)
        self.go(ROOT)

    def go(self, folder):
        background(lambda: self.controller.emulator.listing(folder), lambda names: self.show_folder(folder, names))

    def show_folder(self, folder, names):
        if names is None:
            self.notify(i18n.t("Couldn't open that folder"), "bad")
            return
        self.path = folder
        localization.set_text(self.where, folder)
        self.names.clear()
        if folder.rstrip("/"):
            self.add_item(i18n.t("⬑  Up one folder"), UP)
        for name in names:
            self.add_item(("▸  " if name.endswith("/") else "     ") + name.rstrip("/"), name)
        if not names:
            self.add_item(i18n.t("This folder is empty"), None)

    def add_item(self, text, name):
        item = localization.text_widget(QListWidgetItem, text)
        item.setData(256, name)
        self.names.addItem(item)

    def remote(self, name):
        return posixpath.join(self.path, name.rstrip("/"))

    def enter(self, item):
        name = item.data(256)
        if name == UP:
            self.go(posixpath.dirname(self.path.rstrip("/")) or "/")
        elif name and name.endswith("/"):
            self.go(self.remote(name))

    def save(self):
        chosen = [self.remote(item.data(256)) for item in self.names.selectedItems()
                  if item.data(256) not in (UP, None)]
        sources = chosen or [self.path]
        destination = localization.file_dialog(QFileDialog.getExistingDirectory, self, i18n.t("Save to"), str(Path.home() / i18n.t("Downloads")))
        if not destination:
            return False
        emulator = self.controller.emulator

        def work():
            return [emulator.pull(source, destination) for source in sources]

        def finished(results):
            failed = [reason for ok, reason in results if not ok]
            if failed:
                self.notify(i18n.t("Couldn't copy everything: {value}").format(value=failed[0]), "bad")
            else:
                self.notify(i18n.n("Saved {count} item to {destination}", "Saved {count} items to {destination}",
                                   len(sources)).format(destination=destination), "good")

        self.notify(i18n.t('Copying to {destination}…').format(destination=destination), "text")
        background(work, finished)
        return False
