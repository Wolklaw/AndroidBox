"""Renders Androidbox's pages to PNG files, for looking at a change to the UI without starting Android.

    python tools/ui_shots.py OUTPUT_FOLDER [--size 1280x840] [--theme glitch] [--language fr]

It also lists anything that doesn't fit: cut off, or off the side of the window. "--language long" is a made-up
language whose every string is half as long again as the English, to try the layout before a translation exists.

It runs the real window against a throwaway Androidbox folder, parked off-screen so it never gets in the
way, with the real Windows fonts. Nothing in your own Androidbox folder is read or changed.
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["ANDROIDBOX_HOME"] = tempfile.mkdtemp(prefix="androidbox-shots-")

from PySide6.QtCore import QEvent, QPoint  # noqa: E402
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QLabel, QLineEdit,  # noqa: E402
                               QPushButton, QScrollArea, QWidget)

from androidbox import emulator, i18n, installer, instances  # noqa: E402

# The throwaway folder has no Android tools in it, so pretend the PC is ready for them
installer.is_installed = lambda: True
emulator.hardware_acceleration = lambda: (True, "")

PAGES = ("instances", "screen", "controls", "macros", "library", "settings", "profile", "gamelist")


def settle(app, window):  # window: any widget to lay out
    # The window is parked off-screen, where Qt is slow to lay out what was just shown, so do it by hand
    for _ in range(3):
        app.processEvents()
        # Widgets that were deleted later have to be gone, or they are still in the picture
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        for widget in window.findChildren(QWidget):
            if widget.layout() and widget.isVisible():
                widget.layout().activate()
    app.processEvents()


class LongLanguage:
    """Stands in for a catalog: the English text followed by about half as much filler."""

    def gettext(self, text):
        words = " lorem ipsum dolor sit amet" * (len(text) // 40 + 1)
        return text + words[:max(len(text) // 2, 3)].rstrip() if text.strip() else text

    def ngettext(self, singular, plural, count):
        return self.gettext(singular if count == 1 else plural)

    def pgettext(self, context, text):
        return self.gettext(text)

    def npgettext(self, context, singular, plural, count):
        return self.ngettext(singular, plural, count)


def misfits(window):
    from androidbox.ui.widgets import Modal
    """Text that has less room than it needs, and widgets that stick out of the window."""
    found = []
    for area in window.findChildren(QScrollArea):
        sideways = area.horizontalScrollBar().maximum()
        if area.isVisible() and sideways and isinstance(area.widget(), QWidget) and area.widget().objectName() == "Page":
            found.append(f"page scrolls {sideways}px sideways")
    for modal in window.findChildren(Modal):
        short = modal.body.totalHeightForWidth(modal.card.width()) - modal.card.height()
        if modal.isVisible() and short > 1:
            found.append(f"dialog {short}px too short for its contents")
    for widget in window.findChildren(QWidget):
        if not widget.isVisible() or widget.visibleRegion().isEmpty():
            continue
        wrapping = isinstance(widget, QLabel) and widget.wordWrap()
        if isinstance(widget, QComboBox):
            # Its own size hint is for the longest entry in its list, so measure the one showing
            short = widget.fontMetrics().horizontalAdvance(widget.currentText()) + 40 - widget.width()
            if short > 1:
                found.append(f"QComboBox {short}px short: {widget.currentText()!r}")
        if isinstance(widget, (QPushButton, QLabel)) and not wrapping:
            text = widget.text()
            short = widget.minimumSizeHint().width() - widget.width()
            if text and short > 1:
                found.append(f"{type(widget).__name__} {short}px short: {text!r}")
        if isinstance(widget, QLineEdit) and not widget.text():
            short = widget.fontMetrics().horizontalAdvance(widget.placeholderText()) + 16 - widget.width()
            if short > 1:
                found.append(f"QLineEdit {short}px short: {widget.placeholderText()!r}")
        need = widget.heightForWidth(widget.width()) if wrapping else 0
        if isinstance(widget, (QPushButton, QLabel, QComboBox, QLineEdit)) and not wrapping:
            need = widget.minimumSizeHint().height()
        if need - widget.height() > 2 or (isinstance(widget, (QPushButton, QLabel, QComboBox, QLineEdit))
                                          and need - widget.visibleRegion().boundingRect().height() > 2
                                          and not under_the_fold(widget)):
            found.append(f"{type(widget).__name__} cut off at the bottom: "
                         f"{getattr(widget, 'text', lambda: '')()[:60]!r}")
        right = widget.mapTo(window, QPoint(widget.width(), 0)).x()
        if right > window.width() + 1 and isinstance(widget, (QAbstractButton, QLabel, QComboBox, QLineEdit)):
            found.append(f"{type(widget).__name__} {right - window.width()}px off the window")
    return found


def under_the_fold(widget):
    """Hidden only because its page hasn't been scrolled that far, not because what holds it is too small"""
    child = widget
    while child.parentWidget() and not isinstance(child.parentWidget().parentWidget(), QScrollArea):
        if not child.parentWidget().rect().contains(child.geometry()):
            return False
        child = child.parentWidget()
    return True


def check(name, window):
    for problem in misfits(window):
        print(f"MISFIT {name}: {problem}", flush=True)


def main():
    arguments = sys.argv[1:]
    if not arguments:
        sys.exit(__doc__)
    width, height = 1280, 840
    if "--size" in arguments:
        width, height = (int(part) for part in arguments[arguments.index("--size") + 1].split("x"))
    folder = Path(arguments[0])
    folder.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    if "--language" in arguments:
        language = arguments[arguments.index("--language") + 1]
        if language == "long":
            i18n._translations = LongLanguage()
        else:
            i18n.use(language)
            i18n.install_qt_translator(app)
    from androidbox.ui import tasks, theme, widgets
    from androidbox.ui.widgets import Modal
    from androidbox.ui.inspector import Inspector
    from androidbox.ui.palette import Palette
    from androidbox.ui.popout import PopoutWindow
    from androidbox.ui.theme import Fonts, stylesheet
    from androidbox.ui.window import MainWindow
    if "--theme" in arguments:
        theme.use(arguments[arguments.index("--theme") + 1])
        widgets.refresh_colors()
    Fonts.load()
    app.setStyleSheet(stylesheet())
    window = MainWindow()
    # Problems go to the console, not into a dialog that would end up in the picture
    tasks.relay.on_error = lambda details: print(details, file=sys.stderr, flush=True)
    window.resize(width, height)
    window.move(-4000, 0)
    window.show()
    app.processEvents()
    # A second instance, so the instance grid has more than one card
    window.add_controller(instances.create(window.instances, "Second", cores=4, ram=4096))
    first = next(iter(window.controllers), None)
    for name in PAGES:
        if name == "instances":
            window.select(None)
        else:
            window.select(first)
            window.show_page(name)
        settle(app, window)
        window.grab().save(str(folder / f"{name}.png"))
        print("saved", folder / f"{name}.png", flush=True)
        check(name, window)
    # A few dialogs, which have less room than a page
    window.select(first)
    controller = window.controllers[first]
    dialogs = {"new_instance": window.new_instance, "connect_phone": window.connect_phone,
               "mirrors": window.edit_mirrors, "custom_display": lambda: window.custom_resolution(controller)}
    for name, open_dialog in dialogs.items():
        before = set(window.findChildren(Modal))
        open_dialog()
        settle(app, window)
        window.grab().save(str(folder / f"{name}.png"))
        print("saved", folder / f"{name}.png", flush=True)
        check(name, window)
        for modal in set(window.findChildren(Modal)) - before:
            modal.close_modal()
        settle(app, window)
    # The screens a new user sees first, which are not pages of the window
    for name, widget in (("setup", window.setup), ("no_acceleration", window.no_acceleration)):
        window.stack.addWidget(widget)
        window.stack.setCurrentWidget(widget)
        settle(app, window)
        window.grab().save(str(folder / f"{name}.png"))
        print("saved", folder / f"{name}.png", flush=True)
        check(name, window)
    # A game in its own window, which keeps the narrow vertical toolbar
    popout = PopoutWindow(window, window.controllers[first])
    popout.move(-4000, 0)
    popout.show()
    settle(app, popout)
    popout.grab().save(str(folder / "popout.png"))
    print("saved", folder / "popout.png", flush=True)
    popout.hide()
    window.select(first)
    window.show_page("screen")
    inspector = Inspector(window)
    inspector.refresh(window.controllers[first])
    inspector.resize(272, 760)
    inspector.show()
    app.processEvents()
    inspector.grab().save(str(folder / "inspector.png"))
    inspector.hide()
    window.open_palette()
    settle(app, window)
    window.grab().save(str(folder / "palette.png"))
    field = window.findChild(Palette).field
    field.setText("prox")
    settle(app, window)
    window.grab().save(str(folder / "palette_search.png"))
    print("palette results for 'prox':", [window.findChild(Palette).results.item(i).text()
                                           for i in range(window.findChild(Palette).results.count())], flush=True)
    window.closing = True
    os._exit(0)


main()
