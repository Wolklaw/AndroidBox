import posixpath

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QComboBox, QFileDialog, QListWidget, QListWidgetItem, QSizePolicy

from ..i18n import N_, _, ngettext
from .tasks import background
from .widgets import Modal, label, row

ROOT = "/sdcard"
PLACES = [(N_("Internal storage"), ROOT), (N_("Pictures"), f"{ROOT}/Pictures"),
          (N_("Screenshots"), f"{ROOT}/Pictures/Screenshots"), (N_("Camera photos"), f"{ROOT}/DCIM"),
          (N_("Downloads"), f"{ROOT}/Download"), (N_("Movies"), f"{ROOT}/Movies"),
          (N_("Documents"), f"{ROOT}/Documents")]
UP = ".."


class FileBrowser(Modal):
    """Looks through Android's shared storage and copies what you pick to a folder on the PC"""

    def __init__(self, parent, controller, notify):
        super().__init__(parent, _("Save files from Android"),
                         _("Browse Android's storage, then copy files or whole folders to your PC."), width=580)
        self.controller = controller
        self.notify = notify
        self.path = ROOT
        places = QComboBox()
        for name, folder in PLACES:
            places.addItem(_(name), folder)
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
        self.add(label(_("Double-click a folder to open it. Select several files with Ctrl or Shift. With nothing "
                         "selected, Save copies the whole folder you're in."), "Small", wrap=True))
        self.cancel(_("Close"))
        self.action(_("Save to PC…"), self.save)
        self.go(ROOT)

    def go(self, folder):
        background(lambda: self.controller.emulator.listing(folder), lambda names: self.show_folder(folder, names))

    def show_folder(self, folder, names):
        if names is None:
            self.notify(_("Couldn't open that folder"), "bad")
            return
        self.path = folder
        self.where.setText(folder)
        self.names.clear()
        if folder.rstrip("/"):
            self.add_item(_("⬑  Up one folder"), UP)
        for name in names:
            self.add_item(("▸  " if name.endswith("/") else "     ") + name.rstrip("/"), name)
        if not names:
            self.add_item(_("This folder is empty"), None)

    def add_item(self, text, name):
        item = QListWidgetItem(text)
        item.setData(256, name)
        self.names.addItem(item)

    def remote(self, name):
        return posixpath.join(self.path, name.rstrip("/"))

    def keyPressEvent(self, event):
        # Enter on a folder opens it, like a double-click. On a file, or with the list not focused, it saves
        item = self.names.currentItem() if self.names.hasFocus() else None
        name = item.data(256) if item else None
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and name and (name == UP or name.endswith("/")):
            self.enter(item)
            return
        super().keyPressEvent(event)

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
        owner = self.parentWidget().window()
        destination = QFileDialog.getExistingDirectory(self, _("Save to"), owner.folder_for("pulls"))
        if not destination:
            return False
        owner.remember_folder("pulls", destination)
        emulator = self.controller.emulator

        def work():
            return [emulator.pull(source, destination) for source in sources]

        def finished(results):
            failed = [reason for ok, reason in results if not ok]
            if failed:
                self.notify(_("Couldn't copy everything: {reason}").format(reason=failed[0]), "bad")
            else:
                self.notify(ngettext("Saved {count} item to {destination}",
                                     "Saved {count} items to {destination}",
                                     len(sources)).format(count=len(sources), destination=destination), "good")

        self.notify(_("Copying to {destination}…").format(destination=destination), "text")
        background(work, finished)
        return False
