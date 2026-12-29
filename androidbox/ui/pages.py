import json
import os
import re
import subprocess
import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QPixmap
from shiboken6 import isValid
from PySide6.QtWidgets import (QAbstractSpinBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout,
                               QKeySequenceEdit, QLabel, QLineEdit, QMenu, QPlainTextEdit, QScrollArea, QSizePolicy,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from .. import VERSION, claude, diagnostics, gamelist, helper, i18n, installer, instances, keymap, macros, native, paths, profiles, system, vision
from ..i18n import N_, _, ngettext, pgettext
from .controller import volume_text
from .inspector import Inspector
from .phone import PhoneView
from .tasks import background
from . import remote, theme
from .theme import COLORS, ICONS
from .tools import ToolRail
from .widgets import (Modal, Toggle, avatar, button, card, column, confirm, divider, glyph_css, label, recolor,
                      row, styled)

MODIFIER_KEY = "Win" if native.WINDOWS else "Super"
LINUX_SHORTCUTS = "" if native.WINDOWS else N_(
    " Your desktop may ask you to allow it first. On desktops without a way for programs to listen for shortcuts, "
    "it needs you in the input group.")
STATES = {"on": N_("Running"), "booting": N_("Starting…"), "stopping": N_("Shutting down…"),
          "crashed": N_("Stopped unexpectedly")}


class Bar(QWidget):
    def __init__(self, height=6, busy=False):
        super().__init__()
        self.setFixedHeight(height)
        self.fraction = 0.0
        self.busy = busy
        self.timer = QTimer(self, interval=16, timeout=self.update)
        if busy:
            self.timer.start()

    def set_fraction(self, fraction):
        self.fraction = min(max(fraction, 0.0), 1.0)
        self.update()

    def showEvent(self, event):
        if self.busy:
            self.timer.start()

    def hideEvent(self, event):
        # Its page can go out of view while it is still marked busy, and nothing is left to animate then
        self.timer.stop()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        radius = self.height() / 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["raised"]))
        painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        painter.setBrush(QColor(COLORS["accent"]))
        if self.busy:
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(self.rect()), radius, radius)
            painter.setClipPath(clip)
            cycle = (time.monotonic() % 1.4) / 1.4
            width = self.width() * 0.35
            painter.drawRoundedRect(QRectF(-width + cycle * (self.width() + width), 0, width, self.height()),
                                    radius, radius)
        elif self.fraction > 0:
            painter.drawRoundedRect(QRectF(0, 0, max(self.height(), self.width() * self.fraction), self.height()),
                                    radius, radius)


class Progress(Modal):
    def __init__(self, parent, title, text):
        super().__init__(parent, title, text)
        self.status = self.add(label("", "Small"))
        self.bar = self.add(Bar(8))
        self.finished = False
        self.open()

    def update_progress(self, text, fraction):
        self.status.setText(text)
        self.bar.set_fraction(fraction)

    def done(self, title, text):
        self.finished = True
        self.close_modal()
        modal = Modal(self.parentWidget(), title, text)
        modal.action(_("OK"))
        modal.open()

    def keyPressEvent(self, event):
        if self.finished:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if self.finished:
            super().mousePressEvent(event)


class Page(QScrollArea):
    def __init__(self, width=860):
        super().__init__()
        self.setWidgetResizable(True)
        holder = QWidget()
        holder.setObjectName("Page")
        outer = QHBoxLayout(holder)
        outer.setContentsMargins(24, 24, 24, 32)
        self.content = QWidget()
        self.content.setMaximumWidth(width)
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(16)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        # In the middle, so a wide window has room on both sides, not an empty half on the right
        outer.addStretch(1)
        outer.addWidget(self.content, 100)
        outer.addStretch(1)
        self.setWidget(holder)

    def clear(self):
        while self.body.count():
            item = self.body.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def add(self, *widgets):
        for widget in widgets:
            self.body.addWidget(widget)

    def intro(self, title, text):
        self.add(label(title, "Heading"), label(text, "Muted", wrap=True))


def setting(title, text, control):
    words = column(label(title, "Subheading", wrap=True), label(text, "Small", wrap=True), spacing=2)
    line = QWidget()
    layout = QHBoxLayout(line)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(24)
    layout.addWidget(words, 1)
    layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
    line.setProperty("search", f"{title} {text}".lower())
    line.setProperty("title", title)
    return line


def pair(title, text):
    line = QWidget()
    layout = QHBoxLayout(line)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(16)
    heading = label(title, "Subheading", wrap=True)
    heading.setFixedWidth(130)
    layout.addWidget(heading, 0, Qt.AlignmentFlag.AlignTop)
    layout.addWidget(label(text, "Muted", wrap=True), 1)
    return line


class ScrollSafeComboBox(QComboBox):
    """Ignores the mouse wheel unless its list is open, so scrolling a settings page doesn't change it."""

    def wheelEvent(self, event):
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()  # passes it on to the page, which scrolls instead


def choice(options, current):
    combo = ScrollSafeComboBox()
    for text, value in options:
        combo.addItem(text, value)
    combo.setCurrentIndex(max(0, combo.findData(current)))
    combo.setMinimumWidth(220)
    combo.setCursor(Qt.CursorShape.PointingHandCursor)
    return combo


def show_text(parent, title, text):
    modal = Modal(parent, title, width=640)
    page = QPlainTextEdit(text)
    page.setReadOnly(True)
    page.setMinimumHeight(380)
    styled(page, lambda widget: widget.setStyleSheet(
        f"background: {COLORS['input']}; border: none; border-radius: 8px; padding: 8px;"))
    modal.add(page)
    modal.action(_("Close"))
    return modal.open()


def menu_button(actions):
    more = QToolButton()
    more.setText(ICONS["more"])
    more.setFixedSize(34, 34)
    more.setCursor(Qt.CursorShape.PointingHandCursor)
    more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    styled(more, lambda widget: widget.setStyleSheet(f"""
        QToolButton {{ border: none; border-radius: 8px; background: {COLORS["raised"]}; color: {COLORS["text"]};
                       {glyph_css(14)} }}
        QToolButton:hover {{ background: {COLORS["raised_hover"]}; }}
        QToolButton::menu-indicator {{ image: none; width: 0; }}
    """))
    menu = QMenu(more)
    for text, action in actions:
        if text is None:
            menu.addSeparator()
        else:
            menu.addAction(text, action)
    more.setMenu(menu)
    return more


class StateView(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.reasons = {}
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(10)
        self.badge = avatar(ICONS["screen"], "surface", 88, glyph=True)
        self.title = label("", "Heading")
        self.text = label("", "Muted", wrap=True)
        self.text.setFixedWidth(420)
        self.text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bar = Bar(busy=True)
        self.bar.setFixedWidth(280)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(10)
        for widget in (self.badge, self.title, self.text, self.bar):
            layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(8)
        layout.addLayout(self.actions)
        self.tip = label("", "Small", wrap=True)
        self.tip.setFixedWidth(420)
        self.tip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addSpacing(14)
        layout.addWidget(self.tip, alignment=Qt.AlignmentFlag.AlignHCenter)

    def crash_reason(self, instance):
        """What the emulator's log says went wrong, read once per change to the log rather than on every repaint"""
        try:
            stamp = instance.log.stat().st_mtime_ns
        except OSError:
            return None
        if self.reasons.get(instance.id, (None,))[0] != stamp:
            self.reasons[instance.id] = (stamp, diagnostics.startup_reason(instance))
        return self.reasons[instance.id][1]

    def show_state(self, controller, popped=False):
        while self.actions.count():
            self.actions.takeAt(0).widget().deleteLater()
        state = controller.state
        if popped:
            title = _("Open in its own window")
            text = _("{name} is showing in a separate window.").format(name=controller.instance.name)
        elif state == "booting":
            title = _("Starting Android…")
            text = _("This takes a few seconds, or up to a minute on the very first start.")
        elif state == "stopping":
            title = _("Shutting down…")
            text = _("Android is saving its state so it resumes quickly next time.")
        elif state == "crashed" and controller.boot_failed:
            title = _("Android didn't finish starting")
            text = _("It was still starting after several minutes, so Androidbox stopped it. Save diagnostics "
                     "and attach them to an issue on GitHub so it can be looked into.")
            reason = self.crash_reason(controller.instance)
            if reason:
                text = _("{title}. {advice}").format(title=_(reason[0]), advice=_(reason[1]))
        elif state == "crashed":
            title = _("Android stopped unexpectedly")
            text = _("The log may say why. Starting again usually fixes it.")
            reason = self.crash_reason(controller.instance)
            if reason:
                text = _("{title}. {advice}").format(title=_(reason[0]), advice=_(reason[1]))
        elif state == "on":
            title = _("Connecting…")
            text = _("Android is running. Connecting to its screen.")
        else:
            title = _("Android is off")
            text = _("Start it to use your apps and games. Drop APK files here to install them.")
        self.title.setText(title)
        self.text.setText(text)
        # A different tip each day, only where there is room for one
        self.tip.setText(_("Tip: {tip}").format(tip=_(TIPS[time.localtime().tm_yday % len(TIPS)]))
                         if state in ("off", "crashed") and not popped else "")
        busy = state in ("booting", "stopping", "on") and not popped
        self.bar.setVisible(busy)
        if busy:
            self.bar.timer.start()
        else:
            self.bar.timer.stop()
        recolor(self.badge, "danger" if state == "crashed" and not popped else "surface")
        if popped:
            self.actions.addWidget(button(_("Bring it back"), self.host.toggle_popout, size="large"))
        elif state in ("off", "crashed"):
            self.actions.addWidget(button(_("Start Android"), controller.start, size="large"))
        if state == "crashed" and not popped:
            self.actions.addWidget(button(_("Open log"), controller.open_log, kind="secondary", size="large"))
            self.actions.addWidget(button(_("Save diagnostics"), lambda: self.host.collect_diagnostics(controller),
                                          kind="secondary", size="large"))


# Below this the phone needs the room more than the panel does
INSPECTOR_MIN_WIDTH = 980


class ScreenPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.stack = QStackedWidget()
        self.state = StateView(host)
        self.phone = PhoneView(host)
        self.stack.addWidget(self.state)
        self.stack.addWidget(self.phone)
        # Beside the screen in a pop-out window, which is narrow, and floating under it everywhere else
        self.tools = ToolRail(host, horizontal=not host.popped)
        self.inspector = Inspector(host)
        self.inspector.hide()
        self.edge_to_edge = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.holder = QWidget()
        self.holder.setObjectName("Page")
        self.holder_layout = QVBoxLayout(self.holder)
        self.holder_layout.setContentsMargins(16, 16, 16, 16)
        self.holder_layout.addWidget(self.stack, 1)
        if self.tools.horizontal:
            dock = QHBoxLayout()
            dock.setContentsMargins(0, 12, 0, 0)
            dock.addStretch(1)
            dock.addWidget(self.tools)
            dock.addStretch(1)
            self.holder_layout.addLayout(dock)
        layout.addWidget(self.holder, 1)
        layout.addWidget(self.inspector)
        if not self.tools.horizontal:
            layout.addWidget(self.tools)
        self.phone.editing_changed.connect(lambda _: host.refresh_tools())

    def refresh_inspector(self, controller):
        # Beside the running screen, when asked for, and out of the way in full screen
        show = bool(controller and controller.on and self.host.prefs["inspector"] and not self.edge_to_edge
                    and self.stack.currentWidget() is self.phone and self.width() >= INSPECTOR_MIN_WIDTH)
        self.inspector.setVisible(show)
        if show:
            self.inspector.refresh(controller)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh_inspector(self.host.active())

    def set_edge_to_edge(self, flag):
        self.edge_to_edge = flag
        self.refresh_inspector(self.host.active())
        self.holder_layout.setContentsMargins(0, 0, 0, 0) if flag else \
            self.holder_layout.setContentsMargins(16, 16, 16, 16)

    def refresh(self, controller, popped=False):
        if controller.on and not popped:
            if self.stack.currentWidget() is not self.phone:
                self.stack.setCurrentWidget(self.phone)
                self.phone.setFocus()
        else:
            self.stack.setCurrentWidget(self.state)
            self.state.show_state(controller, popped)
        self.tools.refresh(controller, self.host.prefs, self.phone.editing)
        self.refresh_inspector(controller)


class ControlsPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host

    def refresh(self, controller):
        self.clear()
        prefs = self.host.prefs
        self.intro(_("Game controls"), _("Play with a keyboard, mouse or controller. Place controls on the screen and "
                                         "Androidbox touches there for you. Every game keeps its own layout."))
        package = controller.package if controller.on else None
        controls = keymap.load(package) if package else []
        current = label(package or _("Start Android and open a game to set up its controls."),
                        "Subheading" if package else "Muted", wrap=True)
        edit = button(_("Edit on screen"), self.host.edit_controls)
        edit.setEnabled(bool(package))
        clear = button(_("Clear"), lambda: self.clear_controls(package), kind="secondary")
        clear.setEnabled(bool(controls))
        load = button(_("Import…"), lambda: self.host.import_controls(package), kind="secondary")
        load.setEnabled(bool(package))
        share = button(_("Export…"), lambda: self.host.export_controls(package), kind="secondary")
        share.setEnabled(bool(controls))
        starters = button(_("Starter layouts"), kind="secondary")
        starters.setEnabled(bool(package))
        starter_menu = QMenu(starters)
        listed = gamelist.entry(package) if package and self.host.prefs["game_list"] else None
        if listed and listed.get("controls"):
            count = len(listed["controls"])
            starter_menu.addAction(ngettext("From the game list  ·  {count} control",
                                            "From the game list  ·  {count} controls", count).format(count=count),
                                   lambda: self.host.use_game_setup(None, package))
            starter_menu.addSeparator()
        for name, (what, _controls) in keymap.TEMPLATES.items():
            starter_menu.addAction(_("{name}  ·  {description}").format(name=_(name), description=_(what)),
                                   lambda n=name: self.host.apply_template(package, n))
        starters.setMenu(starter_menu)
        hint = [label(_("The game list has a layout for {name}. Use it from Starter layouts.").format(
            name=listed["name"]), "Muted", wrap=True)] if listed and listed.get("controls") else []
        self.add(card(label(_("Current app"), "Section"), current, *hint, row(edit, clear, None, starters, load, share)))

        enabled = Toggle(prefs["game_controls"])
        enabled.toggled.connect(lambda on: self.host.set_pref("game_controls", on))
        hints = Toggle(prefs["show_hints"])
        hints.toggled.connect(lambda on: self.host.set_pref("show_hints", on))
        self.add(card(setting(_("Use game controls"), _("Turn this off to type normally in games that have controls."),
                              enabled), divider(),
                      setting(_("Show key hints"), _("Draw your controls on top of the game."), hints)))

        if controls:
            rows = [label(_("This game"), "Section")]
            rows += [pair(control.label(), control.describe()) for control in controls]
            self.add(card(*rows, spacing=8))

        kinds = [(_("Tap"), _("Click the screen while editing, then press a key or controller button")),
                 (_("Joystick"), _("Moves with WASD, the D-pad or the left stick. Select it and press four keys to "
                                   "rebind")),
                 (_("Aim"), _("Shooter mode: its key locks the mouse, and moving the mouse turns the camera")),
                 (_("Look"), _("Like Aim, but only while you hold its key")),
                 (_("Fire and Scope"), _("Taps for the left and right mouse buttons while aiming")),
                 (_("Skill"), _("MOBA casting: hold the key, point with the mouse, release to cast")),
                 (_("Turbo"), _("Hold the key to tap the same spot rapidly")),
                 (_("Hold"), _("Press once to hold a spot down, again to let go. For sprint and auto-run")),
                 (_("Swipe"), _("One key performs a drag along an arrow you place")),
                 (_("Tilt"), _("Keys tip the device, like steering a wheel. For racing games. The left stick tilts too")),
                 (_("Macro"), _("One key plays a macro you recorded, and stops it if you press it again")),
                 (_("Zoom"), _("Hold Ctrl and scroll to pinch in and out, no setup needed"))]
        rows = [label(_("Controls you can add"), "Section")]
        rows += [pair(name, what) for name, what in kinds]
        self.add(card(*rows, spacing=8))

        tips = [_("Left-click taps, drag swipes, the scroll wheel scrolls"),
                _("Right-click goes Back, middle-click goes Home"),
                _("Controllers navigate Android too: A is Enter, B is Back, Start is Home"),
                _("Drop APK or XAPK files on the screen to install them")]
        self.add(card(label(_("Mouse, keyboard and controller"), "Section"),
                      *[label(f"•  {tip}", "Muted", wrap=True) for tip in tips], spacing=6))

    def clear_controls(self, package):
        def clear():
            keymap.save(package, [])
            self.host.controls_changed()

        confirm(self.host.dialog_parent(), _("Clear game controls?"),
                _("This removes every control placed for {package}. "
                  "Export them first if you might want them back.").format(package=package),
                _("Clear"), clear, danger=True)


class MacrosPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host

    def refresh(self, controller):
        self.clear()
        self.intro(_("Macros"), _("Record taps, swipes and key presses once, then replay them as often as you like. "
                                  "Macros belong to your profile, so they follow it to every instance and PC."))
        if controller.recording_macro:
            record = button(_("Stop recording"), self.host.toggle_macro, kind="danger")
        else:
            record = button(_("Record a macro"), self.host.record_macro)
        self.add(row(record, None))
        saved = macros.load()
        if not saved:
            self.add(card(label(_("No macros yet. Record one, and it shows up here."), "Muted", wrap=True)))
            return
        rows = [label(_("Saved"), "Section")]
        for number, macro in enumerate(saved):
            if number:
                rows.append(divider())
            rows.append(self.macro_row(controller, macro))
        self.add(card(*rows, spacing=10))

    def macro_row(self, controller, macro):
        name = macro["name"]
        title = QLineEdit(name)
        title.setMaxLength(40)
        title.setFixedWidth(200)
        def rename():
            text = title.text().strip()
            if text and text != name:
                controller.update_macro(name, name=text)

        title.editingFinished.connect(rename)
        display = macro.get("display")
        count = len(macro["events"])
        if display:
            stats = label(ngettext("{duration:.1f} seconds · {count} action · {width}×{height}",
                                   "{duration:.1f} seconds · {count} actions · {width}×{height}",
                                   count).format(duration=macro["duration"], count=count,
                                                 width=display[0], height=display[1]), "Small")
        else:
            stats = label(ngettext("{duration:.1f} seconds · {count} action",
                                   "{duration:.1f} seconds · {count} actions",
                                   count).format(duration=macro["duration"], count=count), "Small")
        if controller.playing == name:
            actions = [button(_("Stop"), controller.stop_macro, kind="danger")]
        else:
            actions = [button(_("Play"), lambda: self.play(controller, macro))]
        group = controller.instance.group
        if group and len(self.host.in_group(group)) > 1:
            others = [c for c in self.host.in_group(group) if c is not controller and c.playing == name]
            if others:
                actions.append(button(_("Stop on {group}").format(group=group),
                                      lambda: self.host.stop_macro_on_group(group, name), kind="danger"))
            else:
                actions.append(button(_("Play on {group}").format(group=group),
                                      lambda: self.host.play_macro_on_group(group, macro), kind="secondary"))
        actions.append(button(_("Edit steps"), lambda: MacroEditor(self.host.dialog_parent(), controller, name).open(),
                              kind="secondary"))
        actions.append(button(_("Delete"), lambda: self.delete(controller, name), kind="secondary"))
        speed = choice([(f"{value:g}×", value) for value in macros.SPEEDS], macro.get("speed", 1.0))
        speed.setMinimumWidth(90)
        speed.currentIndexChanged.connect(lambda: controller.update_macro(name, speed=speed.currentData()))
        repeat = choice([(_(text), count) for count, text in macros.LOOPS], macro.get("loops", 1))
        repeat.setMinimumWidth(150)
        repeat.currentIndexChanged.connect(lambda: controller.update_macro(name, loops=repeat.currentData()))
        wait = choice([(_("{gap:g} s").format(gap=gap) if gap else _("No wait"), gap) for gap in macros.GAPS],
                      macro.get("gap", 0.3))
        wait.setMinimumWidth(110)
        wait.currentIndexChanged.connect(lambda: controller.update_macro(name, gap=wait.currentData()))
        hotkey = QKeySequenceEdit(QKeySequence(macro.get("hotkey", "")))
        hotkey.setMaximumSequenceLength(1)
        hotkey.setClearButtonEnabled(True)
        hotkey.setFixedWidth(150)
        hotkey.editingFinished.connect(lambda: self.set_hotkey(controller, name, hotkey.keySequence().toString()))
        anywhere = Toggle(macro.get("global", False))
        anywhere.toggled.connect(lambda on: self.set_anywhere(controller, name, on))
        how = row(label(_("Speed"), "Small"), speed, label(_("Repeat"), "Small"), repeat,
                  label(_("Wait between"), "Small"), wait, None, spacing=10)
        keys = row(label(_("Hotkey"), "Small"), hotkey, label(_("Works in any program"), "Small"), anywhere, None,
                   spacing=10)
        hint = label(_("Press the hotkey on the screen to play or stop. To use it from any program, turn on Works in "
                       "any program and include Ctrl, Alt, Shift or {modifier}, like Ctrl+1.").format(
                           modifier=MODIFIER_KEY), "Small", wrap=True)
        return column(row(column(title, stats, spacing=4), None, *actions), how, keys, hint, spacing=8)

    def set_hotkey(self, controller, name, text):
        controller.update_macro(name, hotkey=text)
        self.host.update_hotkeys()

    def set_anywhere(self, controller, name, on):
        controller.update_macro(name, **{"global": on})
        self.host.update_hotkeys(announce=True)

    def play(self, controller, macro):
        controller.play_macro(macro)
        self.host.show_page("screen")

    def delete(self, controller, name):
        def delete():
            macros.delete(name)
            controller.macros_changed.emit()

        confirm(self.host.dialog_parent(), _("Delete {name}?").format(name=name),
                _("The macro and its steps are removed. This can't be undone."),
                _("Delete"), delete, danger=True)


TIPS = [
    N_("Press Ctrl+K to search every page, setting, action and saved state."),
    N_("Save the state of an instance before a risky level, and come back to it in a few seconds."),
    N_("Keep a game running: Androidbox opens it again if it closes or crashes."),
    N_("Drop an APK, XAPK or APKS file on this window to install it."),
    N_("Open an instance in its own window, or tile several side by side from All instances."),
    N_("Record a macro with Ctrl+Shift+M and give it a hotkey that works in any program."),
    N_("Slow an instance's network to 3G or EDGE to see how an app copes with a bad signal."),
    N_("Each game keeps its own controls, and its own frame rate if you give it one."),
]

# Shorter names for the jump chips, so the whole row fits
CHIP_NAMES = {
    N_("Saved states"): N_("States"),
    N_("Androidbox helper"): N_("Helper"),
    N_("Troubleshooting"): N_("Fixes"),
    N_("Danger zone"): N_("Danger"),
}


class SettingsPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.sections = []
        # The page is rebuilt whenever anything changes, such as muting or the instance starting. What was typed
        # in the search box and how far down the page was stay put, until another instance's settings are shown
        self.query = ""
        self.shown_for = None
        self.box = None

    def add_finder(self):
        # A search box that narrows the settings as you type, and a chip per section that jumps to it
        self.sections = []
        for index in range(self.body.count()):
            frame = self.body.itemAt(index).widget()
            heading = frame.findChild(QLabel, "Section") if frame and frame.objectName() == "Card" else None
            if heading:
                self.sections.append((heading.text(), frame))
        box = QLineEdit(self.query)
        box.setPlaceholderText(_("Search settings"))
        box.setClearButtonEnabled(True)
        box.textChanged.connect(self.filter)
        self.box = box
        chip_map = {_(key): _(val) for key, val in CHIP_NAMES.items()}
        chips = [button(chip_map.get(name, name), lambda _=False, frame=frame: self.ensureWidgetVisible(frame, 0, 16),
                        kind="chip") for name, frame in self.sections]
        self.chips = column(box, row(*chips, None, spacing=6), spacing=10)
        self.body.insertWidget(2, self.chips)

    def search(self, text):
        if self.box is not None:
            self.box.setText(text)
        # Queued after refresh's own scroll restore, so a search always starts at the top
        QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(0))

    def titles(self):
        return [widget.property("title") for _, frame in self.sections
                for widget in frame.findChildren(QWidget) if widget.property("title")]

    def filter(self, text):
        self.query = text
        words = text.lower().split()
        for name, frame in self.sections:
            lines = [widget for widget in frame.findChildren(QWidget) if widget.property("search")]
            title = name.lower()
            shown = 0
            for line in lines:
                visible = all(word in title or word in line.property("search") for word in words)
                line.setVisible(visible)
                shown += visible
            for divider_line in frame.findChildren(QFrame, "Divider"):
                divider_line.setVisible(not words)
            # Sections made of one bare control, like Name, have no searchable lines and match by title
            frame.setVisible(not words or shown > 0 or (not lines and all(word in title for word in words)))

    def refresh(self, controller):
        instance = controller.instance
        same = self.shown_for == instance.id
        scrolled = self.verticalScrollBar().value() if same else 0
        typing = same and self.box is not None and self.box.hasFocus()
        if not same:
            self.query = ""
        self.shown_for = instance.id
        self.box = None
        self.build(controller)
        if self.box is not None and self.query:
            self.filter(self.query)
            if typing:
                self.box.setFocus()
        # After the rebuilt page has its new height, or the scroll bar can't go back down that far yet
        QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(scrolled))

    def camera_choice(self, controller, field):
        name = getattr(controller.instance, field)
        combo = choice([(_("Automatic"), ""), *([(name, name)] if name else [])], name)
        combo.currentIndexChanged.connect(lambda: self.host.set_hardware(controller, **{field: combo.currentData()}))
        return combo

    def fill_cameras(self, instance, front, back, found):
        for combo, name in ((front, instance.front_camera), (back, instance.back_camera)):
            if not isValid(combo):
                continue
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(_("Automatic"), "")
            for camera in found:
                combo.addItem(camera, camera)
            if name and name not in found:
                combo.addItem(_("{name}  ·  not found").format(name=name), name)
            combo.setCurrentIndex(max(0, combo.findData(name)))
            combo.blockSignals(False)

    def build(self, controller):
        self.clear()
        host = self.host
        instance = controller.instance
        self.intro(_("Settings"), _("Settings for {name}, which runs {android}. Hardware changes "
                                    "apply the next time it starts.").format(name=instance.name,
                                                                             android=instance.android))

        name = QLineEdit(instance.name)
        name.setMaxLength(32)
        name.editingFinished.connect(lambda: host.rename(controller, name.text()))
        self.add(card(label(_("Name"), "Section"), name))
        if instance.real:
            self.phone_settings(controller)
            return

        cores = choice([(ngettext("{count} core", "{count} cores", count).format(count=count), count)
                        for count in system.core_options(instance.cores)], instance.cores)
        memory = choice([(_("{size} GB").format(size=size // 1024) if size % 1024 == 0
                          else _("{size:.1f} GB").format(size=size / 1024), size)
                         for size in system.memory_options(instance.ram)], instance.ram)
        shown = [(f"{instances.preset_label(preset)}  ·  {width}×{height}", preset)
                 for preset, (width, height, _) in instances.RESOLUTIONS.items()]
        if instance.resolution == "Custom":
            shown.append((_("Custom  ·  {width}×{height}  ·  {density} dpi").format(
                width=instance.width, height=instance.height, density=instance.density), "Custom"))
        display = choice([*shown, (_("Custom…"), "custom")], instance.resolution)
        rate = choice([(_("{fps} FPS").format(fps=fps), fps) for fps in instances.FRAME_RATES], instance.fps)
        graphics = choice([(_(name), key) for key, name in instances.GPU_MODES.items()], instance.gpu_mode)
        disk = choice([(_("{size} GB").format(size=size), size) for size in sorted({*instances.DISK_SIZES, instance.disk})],
                      instance.disk)
        limits = sorted({*instances.CPU_LIMITS, instance.cpu_limit} - {0})
        limit = choice([(_("No limit"), 0), *((_("{percent}% of this PC").format(percent=percent), percent)
                                              for percent in limits)], instance.cpu_limit)
        limit.currentIndexChanged.connect(lambda: controller.set_cpu_limit(limit.currentData()))
        cores.currentIndexChanged.connect(lambda: host.set_hardware(controller, cores=cores.currentData()))
        memory.currentIndexChanged.connect(lambda: host.set_hardware(controller, ram=memory.currentData()))
        display.currentIndexChanged.connect(lambda: host.pick_display(controller, display.currentData()))
        rate.currentIndexChanged.connect(lambda: host.set_hardware(controller, fps=rate.currentData()))
        graphics.currentIndexChanged.connect(lambda: host.set_hardware(controller, gpu=graphics.currentData()))
        disk.currentIndexChanged.connect(lambda: host.set_storage(controller, disk.currentData()))
        restart = []
        if controller.state in ("on", "booting"):
            restart = [divider(), row(label(_("Restart Android to use new hardware settings."), "Muted"), None,
                                      button(_("Restart"), controller.restart, kind="secondary"))]
        notes = [label(note, "Muted", wrap=True) for note in instances.hardware_warnings(
            instance, host.instances, system.host_memory(), system.free_gigabytes(instance.folder))]
        self.add(card(label(_("Performance"), "Section"), *notes,
                      setting(_("Processor"), _("More cores help heavy games."), cores), divider(),
                      setting(_("Processor limit"), _("The most of your PC's processor this instance may use, so "
                                                      "several running together leave room for everything else. "
                                                      "Applies right away."), limit), divider(),
                      setting(_("Memory"), _("4 GB suits most apps and games."), memory), divider(),
                      setting(_("Display"), _("Tablet runs in landscape, which most games prefer."), display), divider(),
                      setting(_("Frame rate"), _("Higher is smoother in games that support it, and uses more power."),
                              rate), divider(),
                      setting(_("Graphics"), _("Your graphics card is fastest. If Android crashes while starting, try "
                                               "Automatic, then Software."), graphics), divider(),
                      setting(_("Storage"), _("Room for apps and games. Big games need 64 GB or more. Changing it "
                                              "erases this instance's apps and data."), disk), *restart))

        eco = Toggle(instance.eco)
        eco.toggled.connect(controller.set_eco)
        muted = Toggle(instance.muted)
        muted.toggled.connect(controller.set_muted)
        autostart = Toggle(instance.autostart)
        autostart.toggled.connect(controller.set_autostart)
        quick_boot = Toggle(instance.quick_boot)
        quick_boot.toggled.connect(controller.set_quick_boot)
        webcam = Toggle(instance.camera)
        webcam.toggled.connect(lambda on: host.set_hardware(controller, camera=on))
        front, back = (self.camera_choice(controller, side) for side in ("front_camera", "back_camera"))
        for combo in (front, back):
            combo.setEnabled(instance.camera)
            webcam.toggled.connect(combo.setEnabled)
        host.run(instances.camera_names, lambda found: self.fill_cameras(instance, front, back, found))
        ads = Toggle(instance.block_ads)
        ads.toggled.connect(controller.set_block_ads)
        browser = button(_("Set up"), lambda: host.set_up_browser(controller), kind="secondary")
        proxy = QLineEdit(instance.proxy)
        proxy.setPlaceholderText(_("host:port or socks5://host:port"))
        proxy.setMaximumWidth(260)
        proxy.editingFinished.connect(lambda: host.set_hardware(controller, proxy=proxy.text().strip()))
        proxy_test = button(_("Test"), lambda: host.test_proxy(proxy.text().strip()), kind="secondary")
        proxy_box = row(proxy, proxy_test)
        phone = QLineEdit(instance.phone_number)
        phone.setPlaceholderText("+351 123 456 789")
        phone.setMaximumWidth(260)
        phone.editingFinished.connect(lambda: host.set_hardware(controller, phone_number=phone.text().strip()))
        network = choice([(_(label_), key) for key, (label_, _speed, _delay) in instances.NETWORK_PROFILES.items()],
                         instance.network)
        network.currentIndexChanged.connect(lambda: controller.set_network(network.currentData()))
        mute_text = (_("Silences this instance's media and notification sounds, so a game in the "
                       "background stays quiet. {volume}.").format(volume=volume_text(controller.volume))
                     if controller.on and controller.volume else
                     _("Silences this instance's media and notification sounds, so a game in the "
                       "background stays quiet."))
        autostart_text = (_("Starts this instance whenever Androidbox opens, including when Windows starts it.")
                          if native.WINDOWS else
                          _("Starts this instance whenever Androidbox opens, including when your desktop starts it."))
        self.add(card(label(_("Extras"), "Section"),
                      setting(_("Eco mode"), _("Draws fewer frames and lowers Android's CPU priority. Good for "
                                               "idle games running in the background."), eco), divider(),
                      setting(_("Mute"), mute_text, muted), divider(),
                      setting(_("Start with Androidbox"), autostart_text, autostart), divider(),
                      setting(_("Quick Boot"), _("Saves Android's state when it stops and carries on from there next "
                                                 "time, which starts in seconds. Off means every start is a full boot "
                                                 "and nothing is saved on close: slower to start, but nothing piles up "
                                                 "from the last session. Applies the next time Android starts."),
                              quick_boot), divider(),
                      setting(_("Webcam"), _("Lets Android apps use your PC's webcam as their camera. Applies the "
                                             "next time Android starts."), webcam), divider(),
                      setting(_("Front camera"), _("Which of your PC's cameras Android sees in front."), front), divider(),
                      setting(_("Back camera"), _("The one most apps open. If the one you pick has no picture, such as "
                                                  "OBS's before you start its virtual camera, Android shows a test "
                                                  "picture or plain grey, never another camera."), back), divider(),
                      setting(_("Block ads"), _("Blocks ad networks inside apps and games. It can't remove ads that "
                                                "come from the same servers as the content, like YouTube's."), ads),
                      divider(),
                      setting(_("Ad-free browser"), _("Installs Firefox and uBlock Origin, which blocks ads on every "
                                                      "website, YouTube included."), browser), divider(),
                      setting(_("Network proxy"), _("Routes all of this instance's traffic through a proxy: "
                                                    "host:port or user:pass@host:port for HTTP, or "
                                                    "socks5://user:pass@host:port for SOCKS5. "
                                                    "Good for giving each instance its own IP. Blank means none. "
                                                    "Applies the next time Android starts."),
                              proxy_box), divider(),
                      setting(_("Phone number"), _("The number this instance's SIM reports, for apps that ask for "
                                                   "a real-looking one. Digits, with or without a +. The SIM's "
                                                   "country and carrier follow the number's country code, for "
                                                   "the countries Androidbox knows; +1 keeps the American one. "
                                                   "Blank uses the emulator's own. Applies the next time Android "
                                                   "starts."),
                              phone), divider(),
                      setting(_("Network conditions"), _("Slows this instance's connection to what a phone would get, "
                                                         "to see how an app or game copes. Applies right away."),
                              network)))

        self.add(self.helper_card(controller))
        keep = QLineEdit(instance.keep_running)
        keep.setPlaceholderText("com.example.game")
        keep.setMaximumWidth(260)
        keep.editingFinished.connect(lambda: host.set_automation(controller, keep_running=keep.text().strip()))
        times = {}
        for key in ("start_at", "stop_at"):
            field = QLineEdit(getattr(instance, key))
            field.setPlaceholderText("08:30")
            field.setMaximumWidth(120)
            field.editingFinished.connect(lambda key=key, field=field: host.set_time(controller, key, field.text()))
            times[key] = field
        group = QLineEdit(instance.group)
        group.setPlaceholderText(_("Farm"))
        group.setMaxLength(32)
        group.setMaximumWidth(200)
        group.editingFinished.connect(lambda: host.set_group(controller, group.text()))
        self.add(card(label(_("Automation"), "Section"),
                      setting(_("Group"), _("Instances with the same group start and stop together, from All "
                                            "instances or with androidbox start --group. Blank means none."), group),
                      divider(),
                      setting(_("Keep a game running"), _("Opens this game again whenever it closes or crashes, which "
                                                          "suits idle and farming games. Use its package name, shown on "
                                                          "the Apps page. Blank means off."), keep), divider(),
                      setting(_("Start every day at"), _("Androidbox starts this instance at this time, 24-hour like "
                                                         "08:30. It has to be open, in the tray is fine. Blank means "
                                                         "never."), times["start_at"]), divider(),
                      setting(_("Stop every day at"), _("Shuts this instance down at this time. Blank means never."),
                              times["stop_at"])))

        saved = controller.emulator.snapshots()
        states = choice([(name, name) for name in saved] or [(_("None saved yet"), "")], saved[0] if saved else "")
        states.setEnabled(bool(saved))
        load = button(_("Load"), lambda: host.load_snapshot(controller, states.currentData()), kind="secondary")
        load.setEnabled(bool(saved))
        remove = button(_("Delete"), lambda: host.delete_snapshot(controller, states.currentData()), kind="secondary")
        remove.setEnabled(bool(saved))
        take = button(_("Save…"), lambda: host.save_snapshot(controller), kind="secondary")
        self.add(card(label(_("Saved states"), "Section"),
                      setting(_("Save the current state"), _("Keeps this instance exactly as it is, apps, data and "
                                                             "screen, so you can come back to this moment. Android has "
                                                             "to be running."), take), divider(),
                      setting(_("Go back to a saved state"), _("Loads one you saved earlier. Anything done since is "
                                                               "lost."), row(states, load, remove))))

        preset = button(_("Save…"), lambda: host.save_preset(controller), kind="secondary")
        backup = button(_("Back up"), lambda: host.back_up(controller), kind="secondary")
        self.add(card(label(_("Keep"), "Section"),
                      setting(_("Save as a preset"), _("Keeps this instance's processor, memory, display, frame rate and "
                                                       "extras in your profile, so a new instance can start the same way "
                                                       "on any PC that uses it."), preset), divider(),
                      setting(_("Back up this instance"), _("Saves its apps, data and settings to one file you can "
                                                            "restore from All instances."), backup)))

        redownload = button(_("Redownload"), lambda: host.redownload_image(controller), kind="secondary")
        diagnose = button(_("Save…"), lambda: host.collect_diagnostics(controller), kind="secondary")
        reboot = button(_("Restart"), controller.restart, kind="secondary")
        reboot.setEnabled(controller.state == "on")
        self.add(card(label(_("Troubleshooting"), "Section"),
                      setting(_("Restart Android"), _("A full restart, like turning a phone off and on. It skips Quick "
                                                      "Boot, so Android starts clean instead of where it left off. "
                                                      "Android has to be running."), reboot), divider(),
                      setting(_("Diagnostics"), _("Saves Android's log, this instance's settings and a plain summary of "
                                                  "anything that looks wrong, such as an ARM translator crash, to one "
                                                  "zip. Useful to attach to a bug report."), diagnose), divider(),
                      setting(_("{android} image").format(android=instance.android),
                              _("Gets this instance's Android system image from Google "
                                "again. Worth trying if Android reports it isn't Play "
                                "Protect certified, or otherwise seems broken."),
                              redownload)))

        reset = button(_("Factory reset"), lambda: confirm(
            host.dialog_parent(), _("Factory reset"),
            _("Erase every app and all data on {name}? This can't be undone.").format(name=instance.name),
            _("Erase everything"), controller.factory_reset, danger=True), kind="danger")
        delete = button(_("Delete instance"), lambda: host.delete_instance(controller), kind="danger")
        self.add(card(label(_("Danger zone"), "Section"),
                      setting(_("Factory reset"), _("Erase all apps and data, like a new phone."), reset), divider(),
                      setting(_("Delete instance"), _("Remove this instance and everything in it."), delete)))
        self.add_finder()


    def helper_card(self, controller):
        """The optional helper app: typing text Android's shell can't, and Android's notifications on this PC"""
        host = self.host
        instance = controller.instance
        intro = _("A small app that lets Androidbox type Persian, emoji and other non-Latin text, and show this "
                  "instance's Android notifications on this PC. It has no internet access.")
        if not helper.supported(instance.api):
            return card(label(_("Androidbox helper"), "Section"),
                        label(_("{intro} It needs Android 4.3 or newer, so it isn't offered for {android}.").format(
                            intro=intro, android=instance.android), "Muted", wrap=True))
        installed = controller.helper_installed
        if not controller.on:
            status = _("Start Android to install or remove the helper.")
        elif installed is None:
            status = _("Checking…")
        else:
            status = _("Installed.") if installed else _("Not installed.")
        shown = label(status, "Muted")
        action = button(_("Remove") if installed else _("Install"), lambda: None, kind="secondary")
        action.setEnabled(controller.on and installed is not None)
        notify = Toggle(bool(instance.helper_notifications) and bool(installed))
        notify.setEnabled(controller.on and bool(installed))

        def finished(ok, message):
            if message:
                host.toast(message, "good" if ok else "bad")
            host.update_tray()
            self.refresh(controller)

        def installing(ok, message):
            finished(ok, message or (_("Androidbox helper installed") if ok else _("The helper didn't install")))

        def removed(ok):
            finished(ok, _("Androidbox helper removed") if ok else _("The helper couldn't be removed"))

        def toggled(on):
            def done(ok, message):
                if not ok:
                    notify.blockSignals(True)
                    notify.setChecked(False)
                    notify.blockSignals(False)
                finished(ok, message)
            controller.set_helper_notifications(on, done)

        def pressed():
            action.setEnabled(False)
            shown.setText(_("Working…"))
            if installed:
                controller.remove_helper(removed)
            else:
                controller.install_helper(installing)

        action.clicked.connect(pressed)
        notify.toggled.connect(toggled)
        return card(label(_("Androidbox helper"), "Section"), label(intro, "Muted", wrap=True), divider(),
                    setting(_("Helper app"), _("Installs or removes the helper on this instance."),
                            row(shown, action, spacing=10)), divider(),
                    setting(_("Show Android notifications on this PC"), _("Android's own notifications appear as "
                                                                         "desktop notifications while this instance "
                                                                         "is on. Silent and ongoing ones are "
                                                                         "skipped."), notify))

    def phone_settings(self, controller):
        # A real phone keeps its own hardware, network, storage and system settings, so only what Androidbox
        # adds on top of it is here
        host = self.host
        instance = controller.instance
        autostart = Toggle(instance.autostart)
        autostart.toggled.connect(controller.set_autostart)
        wireless = ":" in instance.device
        phone_desc = (_("Connected over Wi-Fi as {device}. Its screen "
                        "is {width}×{height}. Start this instance to show the phone here; "
                        "stopping it only stops showing it, the phone stays on.").format(
                            device=instance.device, width=instance.width, height=instance.height)
                      if wireless else
                      _("Connected over USB as {device}. Its screen "
                        "is {width}×{height}. Start this instance to show the phone here; "
                        "stopping it only stops showing it, the phone stays on.").format(
                            device=instance.device, width=instance.width, height=instance.height))
        self.add(card(label(_("Your phone"), "Section"),
                      label(phone_desc, "Muted", wrap=True),
                      divider(),
                      setting(_("Start with Androidbox"), _("Shows the phone whenever Androidbox opens, if it's "
                                                            "connected."), autostart)))
        separate = Toggle(instance.separate_screen)
        separate.toggled.connect(controller.set_separate_screen)
        self.add(card(label(_("Separate screen"), "Section"),
                      setting(_("Run games on a separate screen"), _("Androidbox shows the game on a second screen of its "
                                                                     "own, so you can use your phone for other things "
                                                                     "while you play. The app that's open when you turn "
                                                                     "this on moves over. Open other apps from the "
                                                                     "taskbar at the bottom. Sound plays on both."),
                              separate), divider(),
                      label(_("Screenshots, recordings and keymaps follow the separate screen. Claude Code's "
                              "Androidbox tools still see the phone's own screen."), "Muted", wrap=True)))
        self.add(self.helper_card(controller))
        keep = QLineEdit(instance.keep_running)
        keep.setPlaceholderText("com.example.game")
        keep.setMaximumWidth(260)
        keep.editingFinished.connect(lambda: host.set_automation(controller, keep_running=keep.text().strip()))
        self.add(card(label(_("Automation"), "Section"),
                      setting(_("Keep a game running"), _("Opens this game again on the phone whenever it closes or "
                                                          "crashes. Use its package name, shown on the Apps page. Blank "
                                                          "means off."), keep)))
        diagnose = button(_("Save…"), lambda: host.collect_diagnostics(controller), kind="secondary")
        self.add(card(label(_("Troubleshooting"), "Section"),
                      label(_("If the screen stays black, unlock the phone and check that it still allows USB "
                              "debugging for this PC."),
                            "Muted", wrap=True), divider(),
                      setting(_("Diagnostics"), _("Saves the phone's log and a plain summary to one zip. Useful to "
                                                  "attach to a bug report."), diagnose)))
        delete = button(_("Remove phone"), lambda: host.delete_instance(controller), kind="danger")
        self.add(card(label(_("Remove"), "Section"),
                      setting(_("Remove this phone"), _("Takes it off Androidbox's list. Nothing on the phone is "
                                                        "touched."), delete)))
        self.add_finder()


class InstancesPage(Page):
    def __init__(self, host):
        super().__init__(width=900)
        self.host = host
        self.live = []

    def update_live(self):
        # Fresh pictures and meters, without rebuilding the cards under the mouse
        for controller, thumb, stats in self.live:
            try:
                if controller.thumb:
                    thumb.setPixmap(controller.thumb.scaled(thumb.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                            Qt.TransformationMode.SmoothTransformation))
                elif thumb.pixmap():
                    thumb.clear()
                    thumb.setText(controller.instance.initials)
                usage = controller.usage
                stats.setText(_("{cpu:.0f}% CPU  ·  {ram:.1f} GB").format(cpu=usage[0], ram=usage[1]) if usage else "")
            except RuntimeError:
                # The card was rebuilt while this one was waiting to be updated
                continue

    def cards(self):
        """Everything the cards and their buttons are made from that a controller can change"""
        return tuple((controller.state, repr(controller.instance)) for controller in self.host.controllers.values())

    def catch_up(self):
        if self.cards() != self.shown:
            self.refresh()

    def refresh(self):
        self.clear()
        host = self.host
        self.shown = self.cards()
        self.intro(_("Instances"), _("Run several Androids side by side. Each has its own apps, accounts and settings."))
        running = any(c.state not in ("off", "crashed") for c in host.controllers.values())
        stop_all = button(_("Stop all"), host.stop_all, kind="secondary")
        stop_all.setEnabled(running)
        start_all = button(_("Start all"), host.start_all, kind="secondary")
        start_all.setEnabled(any(c.state in ("off", "crashed") for c in host.controllers.values()))
        tile = button(_("Side by side"), host.arrange, kind="secondary")
        tile.setEnabled(any(c.on for c in host.controllers.values()))
        groups = []
        if host.groups():
            groups = [button(_("Groups"), kind="secondary")]
            menu = QMenu(groups[0])
            for number, group in enumerate(host.groups()):
                if number:
                    menu.addSeparator()
                menu.addAction(_("Start {group}").format(group=group), lambda g=group: host.start_group(g))
                menu.addAction(_("Stop {group}").format(group=group), lambda g=group: host.stop_group(g))
            groups[0].setMenu(menu)
        self.add(row(button(_("New instance"), host.new_instance, kind="secondary" if host.controllers else None),
                     button(pgettext("button", "Connect your phone"), host.connect_phone, kind="secondary"),
                     button(pgettext("button", "Restore a backup"), host.restore_backup, kind="secondary"),
                     tile, start_all, stop_all, *groups, None))
        tiles = []
        self.live = []
        for controller in host.controllers.values():
            instance = controller.instance
            color = COLORS["green"] if controller.state == "on" else COLORS["faint"]
            thumb = QLabel(instance.initials)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            thumb.setFixedSize(66, max(66, round(66 * instance.height / instance.width)))
            styled(thumb, lambda widget: widget.setStyleSheet(
                f"background: {COLORS['input']}; border-radius: 8px; color: {COLORS['faint']}; font-size: 18pt;"))
            stats = label("", "Small")
            self.live.append((controller, thumb, stats))
            state_label = _(STATES.get(controller.state, N_("Off")))
            if instance.real:
                line2 = f"{instance.android}  ·  {instance.width}×{instance.height}"
                line3 = (_("Over Wi-Fi  ·  {device}").format(device=instance.device) if ":" in instance.device
                         else _("Over USB  ·  {device}").format(device=instance.device))
            else:
                line2 = f"{instance.android}  ·  {instances.preset_label(instance.resolution)}"
                line3 = ngettext("{cores} core  ·  {ram} GB  ·  {fps} FPS",
                                 "{cores} cores  ·  {ram} GB  ·  {fps} FPS",
                                 instance.cores).format(cores=instance.cores, ram=instance.ram // 1024,
                                                        fps=instance.fps)
            words = column(label(instance.name, "Subheading"),
                           label(f"<span style='color:{color}'>●</span>  {state_label}", "Muted"),
                           label(line2, "Small"),
                           label(line3, "Small"), stats, spacing=2)
            if controller.state in ("off", "crashed"):
                power = button(_("Start"), controller.start)
            else:
                power = button(_("Stop"), controller.stop, kind="secondary")
                power.setEnabled(controller.state != "stopping")
            more = menu_button([
                (_("Open in its own window"), lambda c=controller: host.pop_out(c)),
                (_("Create desktop shortcut"), lambda c=controller: host.shortcut_for(c)),
                (_("Clone"), lambda c=controller: host.clone_instance(c)),
                (_("Back up"), lambda c=controller: host.back_up(c)),
                (None, None),
                (_("Delete"), lambda c=controller: host.delete_instance(c)),
            ])
            actions = row(power, button(_("Open"), lambda c=controller: host.select(c.instance.id), kind="secondary"),
                          None, more, spacing=8)
            tiles.append(card(row(thumb, column(words, None, actions, spacing=10), spacing=14), spacing=0))
        if tiles:
            grid = QWidget()
            layout = QGridLayout(grid)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(12)
            for index, tile_card in enumerate(tiles):
                layout.addWidget(tile_card, index // 2, index % 2)
            layout.setColumnStretch(0, 1)
            layout.setColumnStretch(1, 1)
            self.add(label(_("Your instances · {count}").format(count=len(tiles)), "Section"), grid)
            self.update_live()
        else:
            self.add(card(label(_("Start your first instance"), "Heading"),
                          label(_("An instance is a separate Android with its own apps, accounts and settings."),
                                "Muted", wrap=True),
                          row(button(_("New instance"), host.new_instance), None)))

        sync = Toggle(host.prefs["sync_input"])
        sync.toggled.connect(lambda on: host.set_pref("sync_input", on))
        fps = Toggle(host.prefs["show_fps"])
        fps.toggled.connect(lambda on: host.set_pref("show_fps", on))
        compact = Toggle(host.prefs["compact_tools"])
        compact.toggled.connect(lambda on: host.set_pref("compact_tools", on))
        look = choice([(_(name), value) for name, value in theme.NAMES], host.prefs["theme"])
        look.currentIndexChanged.connect(lambda _, box=look: host.set_theme(box.currentData(), box))
        language = choice(i18n.choices(), host.prefs["language"])
        language.currentIndexChanged.connect(lambda _, box=language: host.set_pref("language", box.currentData()))
        updates = Toggle(host.prefs["check_updates"])
        updates.toggled.connect(lambda on: host.set_pref("check_updates", on))
        automatic = Toggle(host.prefs["auto_update"] and system.can_update())
        automatic.setEnabled(system.can_update())
        automatic.toggled.connect(lambda on: host.set_pref("auto_update", on))
        check_now = button(_("Check now"), host.check_now, kind="secondary")
        shared_list = Toggle(host.prefs["game_list"])
        drafts = Toggle(host.prefs["game_list_drafts"])
        drafts.setEnabled(host.prefs["game_list"])
        shared_list.toggled.connect(lambda on: (host.set_pref("game_list", on), drafts.setEnabled(on)))
        drafts.toggled.connect(lambda on: host.set_pref("game_list_drafts", on))
        access = Toggle(host.prefs["claude_access"])
        access.toggled.connect(lambda on: host.set_pref("claude_access", on))
        if system.can_update():
            check_updates_text = _("You're on Androidbox {version}. Androidbox asks GitHub when it "
                                   "starts, and every few hours while it runs, whether a newer "
                                   "version is out.").format(version=VERSION)
            auto_update_text = _("Fetches a new version in the background and checks "
                                 "it against GitHub's checksum. Androidbox then asks "
                                 "before restarting to install it, so it never "
                                 "restarts on its own.")
        elif system.flatpak():
            check_updates_text = _("You're on Androidbox {version}. Androidbox asks GitHub when it "
                                   "starts, and every few hours while it runs, whether a newer "
                                   "version is out. It only tells you: this copy can't replace itself. "
                                   "Flatpak installs new versions.").format(version=VERSION)
            auto_update_text = _("Fetches a new version in the background and checks "
                                 "it against GitHub's checksum. Androidbox then asks "
                                 "before restarting to install it, so it never "
                                 "restarts on its own. Flatpak does this for this copy.")
        elif native.WINDOWS:
            check_updates_text = _("You're on Androidbox {version}. Androidbox asks GitHub when it "
                                   "starts, and every few hours while it runs, whether a newer "
                                   "version is out. It only tells you: this copy can't replace itself. "
                                   "On SparkOS a new version arrives with the system's own updates.").format(
                                       version=VERSION)
            auto_update_text = _("Fetches a new version in the background and checks "
                                 "it against GitHub's checksum. Androidbox then asks "
                                 "before restarting to install it, so it never "
                                 "restarts on its own. Only the installed app can do this.")
        else:
            check_updates_text = _("You're on Androidbox {version}. Androidbox asks GitHub when it "
                                   "starts, and every few hours while it runs, whether a newer "
                                   "version is out. It only tells you: this copy can't replace itself. "
                                   "On SparkOS a new version arrives with the system's own updates.").format(
                                       version=VERSION)
            auto_update_text = _("Fetches a new version in the background and checks "
                                 "it against GitHub's checksum. Androidbox then asks "
                                 "before restarting to install it, so it never "
                                 "restarts on its own. Only a copy installed with install.sh, outside a "
                                 "read-only system folder, can do this.")
        self.add(card(label(_("Everywhere"), "Section"),
                      setting(_("Sync input"), _("Mirror taps and keys from the instance you're using to every other "
                                                 "running instance. Best when they use the same display setting."), sync),
                      divider(),
                      setting(_("Show FPS and system use"), _("Show frames per second in the corner of the screen, with how "
                                                              "much processor and memory the emulator is using."), fps),
                      divider(),
                      setting(_("Compact toolbar"), _("Make the row of tool buttons under the screen smaller."),
                              compact), divider(),
                      setting(_("Theme"), _("Classic is the default. Glitch matches wolklaw.dev: indigo, mint, sharp "
                                            "corners and a magenta and cyan split that tears now and then. It changes "
                                            "straight away."), look), divider(),
                      setting(_("Interface language"), _("System follows your PC's language when available. Applies "
                                                         "the next time Androidbox opens."), language), divider(),
                      setting(_("Check for updates"), check_updates_text, updates), divider(),
                      setting(_("Download updates automatically"), auto_update_text, automatic), divider(),
                      setting(_("Look for an update now"), _("Checks GitHub right away."), check_now), divider(),
                      setting(_("Game list"), _("Reads the shared list of how well games run from GitHub once a day, "
                                                "shows it on the Apps page and offers a game's setup the first time you "
                                                "open it. Nothing is sent."), shared_list), divider(),
                      setting(_("Draft game list entries as I play"), _("Off unless you turn it on. Notes how long each "
                                                                        "game you installed is in front and whether "
                                                                        "Android closes it with a crash, on this PC only. "
                                                                        "Once you've played a game the list doesn't cover "
                                                                        "for about 10 minutes, Androidbox offers its entry, "
                                                                        "filled in, for you to check and send on GitHub. "
                                                                        "Nothing is sent unless you send it."), drafts),
                      divider(),
                      setting(_("Let Claude Code control Android"), _("Lets Claude Code on this PC tap, type, take "
                                                                       "screenshots and install apps on your running "
                                                                       "instances to test them, as an MCP server or "
                                                                       "through a helper script in your Androidbox "
                                                                       "folder."), access), divider(),
                      setting(_("Remote play"), _("Shows your running instances in a browser on another device on your "
                                                  "network, with taps, keys and typing. It has no sound yet. It uses "
                                                  "plain HTTP, so anyone on your network with the link can control your "
                                                  "instances. Turn it off when you're done."), remote.controls(host))))

        tray = Toggle(host.prefs["close_to_tray"])
        tray.toggled.connect(lambda on: host.set_pref("close_to_tray", on))
        windows = Toggle(system.starts_with_windows())
        windows.toggled.connect(host.set_start_with_windows)
        boss = QKeySequenceEdit(QKeySequence(host.prefs["boss_key"]))
        boss.setMaximumSequenceLength(1)
        boss.setClearButtonEnabled(True)
        boss.setFixedWidth(170)
        boss.editingFinished.connect(lambda: host.set_boss_key(boss.keySequence().toString()))
        move = button(_("Move…"), host.move_files, kind="secondary")
        default_storage = host.prefs["default_storage_path"]
        choose_storage = button(_("Choose…"), host.choose_default_storage, kind="secondary")
        default_storage_default = button(_("Default"), host.clear_default_storage, kind="secondary")
        boss_text = _("A shortcut that works in any program. It hides every Androidbox window "
                      "and mutes Android, and brings them back when you press it again. It needs "
                      "Ctrl, Alt, Shift or {modifier} with a key.").format(modifier=MODIFIER_KEY)
        if LINUX_SHORTCUTS:
            boss_text = _("{text} Your desktop may ask you to allow it first. On desktops without a way for programs "
                          "to listen for shortcuts, it needs you in the input group.").format(text=boss_text)
        storage_text = _("{path}\nWhere a new instance's files go unless you pick somewhere else while creating it. "
                         "Good for keeping big games off a small system drive.").format(
                             path=default_storage or _("The same folder as Androidbox itself"))
        mirror_count = len(host.prefs["mirrors"])
        mirrors_text = (ngettext("{count} added\nOther sources for Android images and tools when Google's servers are "
                                 "slow or blocked. Downloads are still verified against their checksums.",
                                 "{count} added\nOther sources for Android images and tools when Google's servers are "
                                 "slow or blocked. Downloads are still verified against their checksums.",
                                 mirror_count).format(count=mirror_count)
                        if mirror_count else
                        _("Google only\nOther sources for Android images and tools when Google's servers are slow or "
                          "blocked. Downloads are still verified against their checksums."))
        self.add(card(label(_("This PC"), "Section"),
                      setting(_("Keep running in the tray"), _("Closing the window hides Androidbox and leaves Android "
                                                               "running, so idle games keep going. Quit from the tray "
                                                               "icon."), tray), divider(),
                      setting(_("Start with Windows") if native.WINDOWS else _("Start when you sign in"),
                              _("Opens Androidbox in the tray when you sign in, and starts the "
                                "instances set to start with Androidbox."), windows), divider(),
                      setting(_("Boss key"), boss_text, boss),
                      divider(),
                      setting(_("Where Androidbox keeps its files"),
                              _("{home}\nAndroid images, instances and profiles. Move them to another drive if this "
                                "one is running out of space.").format(home=paths.HOME), move), divider(),
                      setting(_("Default location for new instances"), storage_text,
                              row(choose_storage, default_storage_default)), divider(),
                      setting(_("Download mirrors"), mirrors_text,
                              button(_("Edit…"), lambda: host.edit_mirrors(self.refresh), kind="secondary"))))

        shortcuts = [("F11", _("Full screen")), ("Ctrl+Shift+S", _("Screenshot")),
                     ("Ctrl+Shift+R", _("Record the screen")),
                     ("Ctrl+Shift+K", _("Game controls on or off")), ("Ctrl+Shift+E", _("Edit game controls")),
                     ("Ctrl+Shift+M", _("Record a macro")), ("Ctrl+Shift+O", _("Rotate")),
                     ("Ctrl+Shift+W", _("Open in its own window")), ("Ctrl+K", _("Search everything")),
                     ("Ctrl+I", _("Show or hide the inspector")), ("Esc", _("Back in Android"))]
        lines = [row(label(keys, "Subheading"), label(what, "Muted"), None, spacing=16) for keys, what in shortcuts]
        for line in lines:
            line.layout().itemAt(0).widget().setFixedWidth(140)
        self.add(card(label(_("Keyboard shortcuts"), "Section"), *lines, spacing=6))


class ProfilePage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host

    def refresh(self):
        self.clear()
        host = self.host
        self.intro(_("Profile"), _("A profile keeps your game controls, macros, presets and preferences together. "
                                   "Switch profiles to swap all of them at once, or sync one between PCs."))
        self.add(row(button(_("New profile"), host.new_profile),
                     button(_("Import a profile"), host.import_profile, kind="secondary"), None))
        current = profiles.active()
        rows = []
        for name in profiles.names():
            layouts, saved, presets = profiles.summary(name)
            layout_part = ngettext("{count} game layout", "{count} game layouts", layouts).format(count=layouts)
            macro_part = ngettext("{count} macro", "{count} macros", saved).format(count=saved)
            preset_part = ngettext("{count} preset", "{count} presets", presets).format(count=presets)
            detail = _("{layouts}  ·  {macros}  ·  {presets}").format(
                layouts=layout_part, macros=macro_part, presets=preset_part)
            words = column(label(name, "Subheading"), label(detail, "Small"), spacing=2)
            if name == current:
                status = label(_("Active"), "Small")
                styled(status, lambda widget: widget.setStyleSheet(f"color: {COLORS['green']};"))
            else:
                status = button(_("Switch"), lambda n=name: host.switch_profile(n), kind="secondary")
            more = menu_button([
                (_("Rename"), lambda n=name: host.rename_profile(n)),
                (_("Duplicate"), lambda n=name: host.duplicate_profile(n)),
                (_("Export"), lambda n=name: host.export_profile(n)),
                (None, None),
                (_("Delete"), lambda n=name: host.delete_profile(n)),
            ])
            rows.append(row(avatar(instances.initials(name), "accent" if name == current else "raised"),
                            words, None, status, more, spacing=10))
        self.add(card(label(_("Your profiles · {count}").format(count=len(rows)), "Section"), *rows, spacing=12))
        self.add(self.sync_card())
        self.add(self.presets_card(current))

    def sync_card(self):
        host = self.host
        folder = profiles.sync_folder()
        intro = label(_("Pick a folder that OneDrive, Dropbox, Google Drive or Syncthing keeps up to date. Androidbox "
                        "stores your profiles there, so every PC using the same folder shares them. Androidbox never "
                        "uploads anything itself, and your instances and their apps stay on each PC."), "Muted", wrap=True)
        if not folder:
            return card(label(_("Sync between PCs"), "Section"), intro,
                        row(button(_("Choose a folder"), host.choose_sync_folder, kind="secondary"), None))
        lines = [label(_("Sync between PCs"), "Section"), intro, pair(_("Folder"), folder)]
        if profiles.sync_missing():
            warning = label(_("That folder isn't available right now, so Androidbox is using this PC's copy until it "
                              "comes back."), "Small", wrap=True)
            styled(warning, lambda widget: widget.setStyleSheet(f"color: {COLORS['yellow']};"))
            lines.append(warning)
        lines.append(row(button(_("Change folder"), host.choose_sync_folder, kind="secondary"),
                         button(_("Stop syncing"), host.stop_syncing, kind="secondary"), None))
        return card(*lines)

    def presets_card(self, current):
        saved = profiles.presets()
        lines = [label(_("Presets in {name}").format(name=current), "Section")]
        if not saved:
            lines.append(label(_("No presets yet. Open an instance's Settings and choose Save as a preset. They show "
                                 "up when you create a new instance."), "Muted", wrap=True))
        for number, values in enumerate(saved):
            if number:
                lines.append(divider())
            example = instances.from_dict(values, id="preset", slot=0)
            detail = ngettext("{android}  ·  {resolution}  ·  {cores} core  ·  {ram} GB  ·  {fps} FPS",
                              "{android}  ·  {resolution}  ·  {cores} cores  ·  {ram} GB  ·  {fps} FPS",
                              example.cores).format(android=example.android, resolution=instances.preset_label(example.resolution),
                                                    cores=example.cores, ram=example.ram // 1024, fps=example.fps)
            words = column(label(values["name"], "Subheading"), label(detail, "Small"), spacing=2)
            lines.append(row(words, None, button(_("Delete"), lambda n=values["name"]: self.host.delete_preset(n),
                                                 kind="secondary")))
        return card(*lines)


class MacroEditor(Modal):
    """The steps of one macro, with the wait before each and a way to drop the ones you don't want"""

    def __init__(self, parent, controller, name):
        super().__init__(parent, _("Edit {name}").format(name=name),
                         _("Each step is a tap, swipe, hold, key press or smart step. Change how long it waits, or "
                           "remove it. Smart steps wait for the screen, or choose what to do by what is on it."),
                         width=700)
        self.controller = controller
        self.name = name
        self.reading_screen = False
        self.add(row(button(_("Add a smart step at the start"), lambda: self.add_wait(-1), kind="secondary"), None))
        holder = QWidget()
        self.rows = QVBoxLayout(holder)
        self.rows.setContentsMargins(0, 0, 8, 0)
        self.rows.setSpacing(6)
        self.rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll = QScrollArea()
        scroll.setWidget(holder)
        scroll.setWidgetResizable(True)
        scroll.setFixedHeight(380)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Otherwise the dialog stretches to fill the window around it
        scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.add(scroll)
        self.action(_("Done"))
        self.render()

    def macro(self):
        return json.loads(macros.file(self.name).read_text())

    def render(self):
        while self.rows.count():
            self.rows.takeAt(0).widget().deleteLater()
        found = macros.actions(self.macro())
        if not found:
            self.rows.addWidget(label(_("This macro has no steps left."), "Muted"))
        for number, action in enumerate(found):
            wait = QDoubleSpinBox()
            wait.setRange(0.0, 600.0)
            wait.setDecimals(2)
            wait.setSingleStep(0.1)
            wait.setSuffix(_(" s"))
            wait.setValue(action["wait"])
            wait.setFixedWidth(96)
            wait.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            wait.editingFinished.connect(lambda n=number, box=wait: self.change_wait(n, box))
            step = label(f"{number + 1}", "Small")
            step.setFixedWidth(26)
            extra = []
            if "step" in action:
                if "reference" in action["step"] or "picture" in action["step"]:
                    status = label("", "Small")
                    extra = [status, button(_("Check now"), lambda _=False, a=action, s=status: self.check(a, s),
                                            kind="secondary")]
                if action["step"].get("wait") not in ("end", "repeat"):
                    extra.append(button(_("Settings"), lambda _=False, n=number, a=action: self.settings(n, a),
                                        kind="secondary"))
            else:
                extra = [button(_("Add after"), lambda _=False, n=number: self.add_wait(n), kind="secondary")]
            self.rows.addWidget(row(step, label(action["label"], wrap=True), None, label(_("Waits"), "Small"), wait,
                                    *extra,
                                    button(_("Remove"), lambda _=False, n=number: self.remove(n), kind="secondary"),
                                    spacing=10))

    def save(self, macro):
        macros.write(macro)
        self.controller.macros_changed.emit()
        self.render()

    def change_wait(self, number, box):
        macro = self.macro()
        if abs(macros.actions(macro)[number]["wait"] - box.value()) > 0.004:
            self.save(macros.set_wait(macro, number, box.value()))

    def remove(self, number):
        self.save(macros.remove_action(self.macro(), number))

    def display(self):
        instance = self.controller.instance
        return self.macro().get("display") or [instance.width, instance.height]

    def ready(self):
        bridge, instance = self.controller.bridge, self.controller.instance
        if not bridge:
            self.controller.notify.emit(_("Start Android to add or check wait steps"), "text")
            return None
        if list(self.display()) != [instance.width, instance.height]:
            self.controller.notify.emit(_("This macro was recorded on a different display size than this instance"),
                                        "bad")
            return None
        return bridge

    def settings(self, number, action):
        StepSettings(self.parent(), action["step"],
                     lambda changes: self.save(macros.update_step(self.macro(), number, **changes))).open()

    def add_wait(self, after):
        bridge = self.ready()
        if not bridge or self.reading_screen:
            return
        # A phone's screenshot comes over adb, which can take seconds on Wi-Fi: not on the window's thread
        self.reading_screen = True
        background(bridge.screenshot, lambda png: self.wait_step(bridge, after, png),
                   lambda _: self.wait_step(bridge, after, b""))

    def wait_step(self, bridge, after, png):
        self.reading_screen = False
        try:
            if not self.isVisible():
                return
        except RuntimeError:
            # The editor was closed while the screen was on its way
            return
        pixmap = QPixmap()
        pixmap.loadFromData(png)
        if pixmap.isNull():
            self.controller.notify.emit(_("Couldn't read the screen"), "bad")
            return
        WaitStepDialog(self.parent(), bridge, self.display(), pixmap,
                       lambda steps, count: self.save(macros.add_steps(self.macro(), after, steps, count))).open()

    def check(self, action, status):
        bridge = self.ready()
        if not bridge:
            return
        if "picture" in action["step"]:
            status.setText(_("Found it") if macros.locate(bridge, self.display(), action["step"])
                           else _("Not on the screen right now"))
            return
        gap = macros.distance(bridge, self.display(), action["step"])
        if gap is None:
            status.setText(_("Can't read the screen"))
        elif gap <= action["step"].get("tolerance", 0.08):
            status.setText(_("Matches now"))
        else:
            status.setText(_("Doesn't match ({percent:.0f}% different)").format(percent=gap * 100))


class StepSettings(Modal):
    """Changes how strict a smart step is and how long it tries. What it looks at stays as it was marked"""

    def __init__(self, parent, step, on_save):
        super().__init__(parent, _("Step settings"), describe_for_settings(step), width=520)
        self.step = step
        self.on_save = on_save
        kind = step.get("wait")
        self.fields = {}
        if kind in macros.AREA_KINDS or kind == "find":
            self.fields["tolerance"] = choice([(_("{level} match").format(level=_(text)), value)
                                               for value, text in vision.TOLERANCES],
                                              self.closest(step.get("tolerance", 0.08)))
        if kind == "still":
            self.fields["hold"] = choice([(_("Still for {value:g} s").format(value=value), value)
                                          for value in macros.HOLDS], step.get("hold", 1.0))
        if kind in ("area", "still", "find"):
            self.fields["timeout"] = choice([(_(text), value) for value, text in macros.TIMEOUTS],
                                            step.get("timeout", 30))
        if kind == "until":
            self.fields["max"] = choice([(_("At most {value} times").format(value=value), value)
                                         for value in macros.REPEATS], step.get("max", 50))
        if kind != "if":
            self.fields["then"] = choice([(_("Stop the macro"), "stop"), (_("Carry on anyway"), "go")],
                                         step.get("then", "stop"))
        for name, widget in self.fields.items():
            self.add(widget)
        self.cancel()
        self.action(_("Save"), self.save)

    @staticmethod
    def closest(value):
        return min((tolerance for tolerance, _ in vision.TOLERANCES), key=lambda option: abs(option - value))

    def save(self):
        self.on_save({name: widget.currentData() for name, widget in self.fields.items()})
        return True


def describe_for_settings(step):
    return _("{description}. To look at something else, remove the step and add it again.").format(
        description=macros.describe_step(step))


class AreaPicker(QWidget):
    """A screenshot to drag a rectangle across. The area is kept as fractions of the screen"""

    def __init__(self, pixmap):
        super().__init__()
        self.pixmap = pixmap
        self.region = None
        self.anchor = None
        self.setFixedSize(640, 330)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def image_rect(self):
        scaled = self.pixmap.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRectF((self.width() - scaled.width()) / 2, (self.height() - scaled.height()) / 2,
                      scaled.width(), scaled.height())

    def fraction(self, point):
        rect = self.image_rect()
        return (min(max((point.x() - rect.left()) / rect.width(), 0.0), 1.0),
                min(max((point.y() - rect.top()) / rect.height(), 0.0), 1.0))

    def chosen(self):
        return self.region if self.region and self.region[2] >= 0.02 and self.region[3] >= 0.02 else None

    def mousePressEvent(self, event):
        self.anchor = self.fraction(event.position())
        self.region = (*self.anchor, 0.0, 0.0)
        self.update()

    def mouseMoveEvent(self, event):
        if self.anchor:
            x, y = self.fraction(event.position())
            self.region = (min(x, self.anchor[0]), min(y, self.anchor[1]),
                           abs(x - self.anchor[0]), abs(y - self.anchor[1]))
            self.update()

    def mouseReleaseEvent(self, event):
        self.anchor = None

    def paintEvent(self, event):
        painter = QPainter(self)
        rect = self.image_rect()
        painter.drawPixmap(rect.toRect(), self.pixmap)
        if self.region:
            left, top, span_x, span_y = self.region
            box = QRectF(rect.left() + left * rect.width(), rect.top() + top * rect.height(),
                         span_x * rect.width(), span_y * rect.height())
            accent = QColor(COLORS["accent"])
            painter.setPen(QPen(accent, 2))
            fill = QColor(accent)
            fill.setAlpha(60)
            painter.setBrush(fill)
            painter.drawRect(box)


class WaitStepDialog(Modal):
    AREA_HINT = N_("Drag a box over something that only appears at the right moment, like a button or a title. "
                   "This is the screen as it is right now.")

    def __init__(self, parent, bridge, display, pixmap, on_add):
        super().__init__(parent, _("Add a smart step"), _("Make the macro wait for the game, or choose what to do by "
                         "what is on the screen."), width=700)
        self.bridge = bridge
        self.display = display
        self.on_add = on_add
        self.kind = choice([(_("Wait until the marked area looks the way it does now"), "area"),
                            (_("Wait until the screen stops changing (loading screens)"), "still"),
                            (_("If the marked area looks the way it does now, do the next steps"), "if"),
                            (_("Repeat the next steps until the marked area looks the way it does now"), "until"),
                            (_("Tap the marked picture wherever it shows up"), "find")], "area")
        self.kind.currentIndexChanged.connect(self.kind_changed)
        self.picker = AreaPicker(pixmap)
        self.hint = label(_(self.AREA_HINT), "Small", wrap=True)
        self.tolerance = choice([(_("{level} match").format(level=_(text)), value)
                                 for value, text in vision.TOLERANCES], 0.08)
        self.hold = choice([(_("Still for {value:g} s").format(value=value), value) for value in macros.HOLDS], 1.0)
        self.timeout = choice([(_(text), value) for value, text in macros.TIMEOUTS], 30)
        self.repeats = choice([(_("At most {value} times").format(value=value), value) for value in macros.REPEATS], 50)
        self.count = choice([(ngettext("The next {value} step", "The next {value} steps", value).format(value=value),
                              value) for value in range(1, 11)], 1)
        self.then = choice([(_("Stop the macro"), "stop"), (_("Carry on anyway"), "go")], "stop")
        self.give_up = label(_("Give up after"), "Small")
        self.covers = label(_("Covers"), "Small")
        self.add(self.kind)
        self.add(self.picker)
        self.add(self.hint)
        self.add(row(label(_("Match"), "Small"), self.tolerance, self.hold, self.covers, self.count, None, spacing=10))
        self.add(row(self.give_up, self.timeout, self.repeats, label(_("Then"), "Small"), self.then, None, spacing=10))
        self.cancel()
        self.action(_("Add step"), self.add_step)
        self.kind_changed()

    def kind_changed(self):
        kind = self.kind.currentData()
        area = kind in macros.AREA_KINDS or kind == "find"
        for widget in (self.picker, self.hint, self.tolerance):
            widget.setVisible(area)
        self.hint.setText(_("Drag a small box around a button or icon. The macro looks for it anywhere on the "
                            "screen and taps its middle.") if kind == "find" else _(self.AREA_HINT))
        self.hold.setVisible(kind == "still")
        self.timeout.setVisible(kind in ("area", "still", "find"))
        self.give_up.setVisible(kind in ("area", "still", "find"))
        self.repeats.setVisible(kind == "until")
        self.covers.setVisible(kind in ("if", "until"))
        self.count.setVisible(kind in ("if", "until"))
        self.then.setVisible(kind != "if")

    def add_step(self):
        kind = self.kind.currentData()
        timeout, then = self.timeout.currentData(), self.then.currentData()
        if kind == "still":
            self.on_add([macros.new_step("still", timeout=timeout, hold=self.hold.currentData(), then=then)], 1)
            return True
        region = self.picker.chosen()
        if not region:
            self.hint.setText(_("Drag a box over the part of the screen to look at first."))
            return False
        region = vision.clean_region(region)
        if kind == "find":
            picture = macros.mark_picture(self.bridge, self.display, region)
            if picture is None:
                self.hint.setText(_("Couldn't read the screen. Try again."))
                return False
            if max(picture["w"], picture["h"]) > vision.MAX_PICTURE:
                self.hint.setText(_("That box is too big to search for. Drag a smaller one around just the button "
                                    "or icon."))
                return False
            if vision.flat(vision.decode(picture["pixels"])):
                self.hint.setText(_("That part of the screen is nearly one colour, so it would match almost "
                                    "anywhere. Include some of the icon's edge or its drawing."))
                return False
            self.on_add([macros.new_step("find", region, picture=picture, tolerance=self.tolerance.currentData(),
                                         timeout=timeout, then=then, display=self.display)], 1)
            return True
        seen = macros.look(self.bridge, self.display, {"wait": "area", "region": region})
        if seen is None:
            self.hint.setText(_("Couldn't read the screen. Try again."))
            return False
        step = macros.new_step(kind, region, vision.encode(seen), self.tolerance.currentData(), timeout, then=then,
                               repeats=self.repeats.currentData())
        steps = {"area": [step], "if": [step, macros.new_step("end")],
                 "until": [macros.new_step("repeat"), step]}[kind]
        self.on_add(steps, self.count.currentData())
        return True


GAME_FRAME_RATES = (30, 60, 90, 120, 144, 240)
GENERIC_WORDS = {"android", "app", "apps", "game", "games", "mobile", "gp", "google", "free", "lite", "prod", "release"}


def app_name(package):
    # Android keeps an app's real name inside its package, so this guesses one from the package's own name
    parts = [part for part in package.split(".") if part]
    fallback = parts[-1] if parts else package
    word = next((part for part in reversed(parts) if part.lower() not in GENERIC_WORDS), fallback)
    return re.sub(r"[_-]+", " ", word).strip().title() or package


MEMORY_EVERY = 8000


def memory_text(kilobytes):
    megabytes = kilobytes / 1024
    return (_("{size:.1f} GB").format(size=megabytes / 1024) if megabytes >= 1024
            else _("{size:.0f} MB").format(size=megabytes))


# Rows of the Apps page built before it first shows, and in each turn after that
FIRST_ROWS, NEXT_ROWS = 12, 8


def filter_rows(box, apply):
    """Runs apply, which shows and hides the rows in box, with one new layout at the end instead of one per row"""
    box.layout().setEnabled(False)
    apply()
    box.layout().setEnabled(True)
    box.layout().invalidate()


class LibraryPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.query = ""
        self.checking_list = False
        # Memory per running app, asked of Android only while this page is in view. One call covers every app
        self.used = {}
        self.used_for = None
        self.measuring = False
        self.lines = {}
        self.shown = None
        self.drawn = None
        # Counts builds, so rows still waiting to be added are dropped once the page is built again
        self.generation = 0
        self.meter = QTimer(self, interval=MEMORY_EVERY, timeout=self.measure)

    def showEvent(self, event):
        self.meter.start()
        self.measure()

    def hideEvent(self, event):
        self.meter.stop()

    def measure(self):
        controller = self.host.active()
        if self.measuring or not controller or not controller.on or not controller.running \
                or self.host.page != "library" or not self.isVisible():
            return
        self.measuring = True

        def done(found):
            self.measuring = False
            if self.host.active() is controller:
                self.used, self.used_for = found, controller
                self.show_memory(controller)

        self.host.run(controller.emulator.memory, done, lambda _: setattr(self, "measuring", False))

    def show_memory(self, controller):
        for package, (line, base) in self.lines.items():
            kilobytes = self.used.get(package) if self.used_for is controller else None
            running = package in controller.running
            try:
                line.setText(f"{base}  ·  {memory_text(kilobytes)}" if running and kilobytes else base)
            except RuntimeError:
                pass

    @staticmethod
    def contents(controller):
        """What a controller puts on this page, or None while it is still looking, so that is tried again"""
        if controller.on and controller.apps is None:
            return None
        return (controller, controller.on, tuple(controller.apps or ()), frozenset(controller.running),
                controller.instance.name, getattr(controller.instance, "api", None))

    def catch_up(self, controller):
        if self.shown is None or self.contents(controller) != self.shown:
            self.refresh(controller)

    def inputs(self, controller):
        """Everything the page is made from, to tell whether coming back to it needs it built again"""
        folder = profiles.keymaps()
        return (self.contents(controller), self.host.prefs["game_list"], self.host.prefs.get("theme"),
                id(gamelist.games()), repr(profiles.games()), str(folder),
                sorted(os.listdir(folder)) if folder.is_dir() else [])

    def visit(self, controller):
        """For coming to the page: building a long list of apps takes long enough to be felt, so it is kept"""
        if self.shown is None or self.inputs(controller) != self.drawn:
            self.refresh(controller)
        elif controller.on and self.host.prefs["game_list"]:
            self.check_list(controller)

    def refresh(self, controller):
        # Read before the old rows go: where the page is scrolled to
        scrolled = self.verticalScrollBar().value()
        self.generation += 1
        generation = self.generation
        self.clear()
        self.lines = {}
        self.drawn = self.inputs(controller)
        self.shown = self.contents(controller)
        host = self.host
        self.intro(_("Apps and games"), _("What's installed on {name}. Open one, give a game its own "
                                          "frame rate, or put a shortcut to it on your desktop.").format(
                                              name=controller.instance.name))
        if not controller.on:
            self.add(card(label(_("Start Android to see what's installed."), "Muted"),
                          row(button(_("Start Android"), controller.start), None)))
            return
        if controller.apps is None:
            self.add(card(label(_("Looking at what's installed…"), "Muted")))
            def look():
                found = controller.emulator.apps()
                return found, controller.emulator.running_apps(found)

            host.run(look, lambda result: self.loaded(controller, *result), lambda _: None)
            return
        use_list = host.prefs["game_list"]
        if use_list:
            self.check_list(controller)
        refresh = button(_("Refresh"), lambda: self.reload(controller), kind="secondary")
        browse = button(_("Game list"), lambda: host.show_page("gamelist"), kind="secondary")
        browse.setVisible(use_list)
        search = QLineEdit(self.query)
        search.setPlaceholderText(_("Search apps"))
        search.setClearButtonEnabled(True)
        search.setMinimumWidth(220)
        stop_all = button(_("Stop all"), lambda: host.stop_all_apps(controller), kind="secondary")
        stop_all.setVisible(bool(controller.running))
        install = button(_("Install APK…"), lambda: host.pick_apps(controller), kind="secondary")
        self.add(row(search, None, stop_all, browse, install, refresh))
        found = []
        # Running apps first, then by name
        order = sorted(controller.apps, key=lambda p: (p not in controller.running, app_name(p).lower()))
        total = len(order)

        def make(package):
            name = app_name(package)
            own = profiles.game(package).get("fps", 0)
            rates = [(_("Frame rate: same as instance"), 0),
                     *[(_("{fps} FPS").format(fps=fps), fps) for fps in GAME_FRAME_RATES]]
            rate = choice(rates, own)
            rate.setMinimumWidth(210)
            rate.currentIndexChanged.connect(lambda _, p=package, box=rate: host.set_game_fps(controller, p,
                                                                                               box.currentData()))
            alive = package in controller.running
            setup = _("  ·  controls set up") if keymap.profile(package).exists() else ""
            listed = gamelist.entry(package) if use_list else None
            name = listed["name"] if listed else name
            base = package + setup + (_("  ·  running") if alive else "")
            detail = label(base, "Small")
            self.lines[package] = (detail, base)
            lines = [label(name, "Subheading"), detail]
            if listed:
                lines.append(self.list_line(controller, listed))
            words = column(*lines, spacing=2)
            from_list = [(_("Use the game list setup"), lambda p=package: host.use_game_setup(controller, p))] \
                if listed and (listed.get("fps") or listed.get("controls")) else []
            notes = [(_("Game list notes"), lambda found=listed: self.show_notes(found))] \
                if listed and listed.get("notes") else []
            more = menu_button([
                (_("Force stop"), lambda p=package: host.stop_app(controller, p)),
                (_("Create desktop shortcut"), lambda p=package: host.shortcut_for(controller, p)),
                (None, None),
                *from_list, *notes,
                *([(_("Share to the game list…"),
                    lambda p=package, n=name: host.share_to_game_list(controller.instance.api, p, n)),
                   (None, None)] if use_list else []),
                (_("Clear data"), lambda p=package: host.clear_app_data(controller, p)),
                (_("Uninstall"), lambda p=package: host.uninstall_app(controller, p)),
            ])
            actions = [button(_("Stop"), lambda _=False, p=package: host.stop_app(controller, p), kind="secondary")] \
                if alive else []
            line = row(avatar(instances.initials(name), "raised"), words, None, rate, *actions,
                       button(_("Open"), lambda _=False, p=package: self.open_app(controller, p)), more, spacing=10)
            found.append((f"{name} {package}".lower(), line))
            return line

        if order:
            heading = label("", "Section")
            nothing = label(_("No apps match that search."), "Muted")

            # A page that was scrolled down is built whole, or it would jump back up while the rows arrive
            first = total if scrolled else min(total, FIRST_ROWS)
            box = card(heading, nothing, *[make(package) for package in order[:first]], spacing=12)

            def narrow(text):
                self.query = text
                words = text.lower().split()
                shown = 0

                def apply():
                    nonlocal shown
                    for haystack, line in found:
                        match = all(word in haystack for word in words)
                        line.setVisible(match)
                        shown += match
                    nothing.setVisible(not shown and len(found) == total)

                filter_rows(box, apply)
                heading.setText(_("Installed · {total}").format(total=total) if not words or shown == total
                                else _("Installed · {shown} of {total}").format(shown=shown, total=total))

            def add_more(start):
                if generation != self.generation or start >= total:
                    return
                for package in order[start:start + NEXT_ROWS]:
                    box.layout().addWidget(make(package))
                narrow(self.query)
                self.show_memory(controller)
                QTimer.singleShot(0, lambda: add_more(start + NEXT_ROWS))

            search.textChanged.connect(narrow)
            narrow(self.query)
            self.add(box)
            self.show_memory(controller)
            QTimer.singleShot(0, lambda: add_more(first))
        else:
            self.add(card(label(_("Nothing installed yet. Get apps from Google Play, or drop an APK file on the "
                                  "screen."), "Muted", wrap=True)))

    def list_line(self, controller, listed):
        line = label(_("Game list: {summary}").format(summary=gamelist.summary(listed, controller.instance.api)),
                     "Small")
        tone = {"yes": "green", "partly": "yellow", "no": "red"}[listed["works"]]
        styled(line, lambda widget: widget.setStyleSheet(f"color: {COLORS[tone]};"))
        tip = [listed["notes"]] if listed.get("notes") else []
        if listed.get("instance"):
            tip.append(_("Suggested instance: {summary}. Make one on the Game list page.").format(
                summary=gamelist.instance_summary(listed)))
        if tip:
            line.setToolTip("\n\n".join(tip))
        return line

    def show_notes(self, listed):
        modal = Modal(self.host.dialog_parent(), listed["name"], listed["notes"])
        modal.action(_("Close"))
        modal.open()

    def check_list(self, controller):
        # The list changes rarely, so it is downloaded at most once a day, in the background
        if self.checking_list or not gamelist.stale():
            return
        self.checking_list = True
        before = gamelist.games()

        def done(found):
            self.checking_list = False
            if found != before and self.host.page == "library" and self.host.active() is controller:
                self.refresh(controller)

        self.host.run(gamelist.refresh, done, lambda _: setattr(self, "checking_list", False))

    def loaded(self, controller, found, running):
        controller.apps = found
        controller.running = running
        if self.host.page == "library" and self.host.active() is controller:
            self.refresh(controller)

    def reload(self, controller):
        controller.apps = None
        self.refresh(controller)

    def open_app(self, controller, package):
        controller.launch(package)
        self.host.show_page("screen")


LIST_FILTERS = ((N_("Every game"), ""), (N_("Works"), "yes"), (N_("Partly works"), "partly"),
                (N_("Doesn't work"), "no"), (N_("Installed here"), "installed"), (N_("Has a setup"), "setup"))


def when(seconds_ago):
    if seconds_ago < 90:
        return _("just now")
    if seconds_ago < 90 * 60:
        minutes = round(seconds_ago / 60)
        return ngettext("{count} minute ago", "{count} minutes ago", minutes).format(count=minutes)
    if seconds_ago < 36 * 60 * 60:
        hours = round(seconds_ago / 3600)
        return ngettext("{count} hour ago", "{count} hours ago", hours).format(count=hours)
    days = round(seconds_ago / 86400)
    return ngettext("{count} day ago", "{count} days ago", days).format(count=days)


class GameListPage(Page):
    """Every game on the shared list, not only the installed ones, with what to do about each"""

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.query = ""
        self.only = ""
        self.fetching = False

    def refresh(self, controller=None):
        self.clear()
        host = self.host
        controller = host.active()
        self.intro(_("Game list"), _("How well games run on Androidbox, from people who checked them. Use a game's "
                                     "setup to start with its frame rate and controls, or add a game you've checked."))
        if not host.prefs["game_list"]:
            self.add(card(label(_("The game list is off, so Androidbox doesn't read it from GitHub."), "Muted",
                                wrap=True),
                          row(button(_("Turn it on"), lambda: (host.set_pref("game_list", True), self.fetch())), None)))
            return
        games = gamelist.games()
        checked = gamelist.checked()
        if self.fetching:
            status = _("Reading the list from GitHub…")
        elif checked:
            game_count = ngettext("{count} game", "{count} games", len(games)).format(count=len(games))
            status = _("{games}  ·  updated {when}").format(games=game_count, when=when(time.time() - checked))
        else:
            status = _("Not read from GitHub yet.")
        fetch = button(_("Check now"), self.fetch, kind="secondary")
        fetch.setEnabled(not self.fetching)
        contribute = button(_("Add a game"), lambda: host.open_link(gamelist.CONTRIBUTE), kind="secondary")
        self.add(row(label(status, "Muted"), None, contribute, fetch))
        if not games:
            if not checked and not self.fetching:
                self.fetch()
            self.add(card(label(_("Nothing to show yet. The list downloads from GitHub the first time you open it, "
                                  "and is kept for when you're offline."), "Muted", wrap=True)))
            return

        self.drafts()
        installed = set(controller.apps or []) if controller and controller.on else set()
        if controller and controller.on and controller.apps is None:
            host.run(controller.emulator.apps, lambda found: self.apps_loaded(controller, found), lambda _: None)
        search = QLineEdit(self.query)
        search.setPlaceholderText(_("Search games"))
        search.setClearButtonEnabled(True)
        search.setMinimumWidth(220)
        only = choice([(_(text), value) for text, value in LIST_FILTERS], self.only)
        only.setMinimumWidth(180)
        self.add(row(search, only, None))

        heading = label("", "Section")
        nothing = label(_("No games match."), "Muted")
        rows = []
        for entry in sorted(games.values(), key=lambda found: found["name"].lower()):
            line = self.game_row(controller, entry, entry["package"] in installed)
            haystack = f"{entry['name']} {entry['package']}".lower()
            tags = {entry["works"]} | ({"installed"} if entry["package"] in installed else set()) | \
                ({"setup"} if entry.get("fps") or entry.get("controls") else set())
            rows.append((haystack, tags, line))

        def narrow(*_args):
            self.query = search.text()
            self.only = only.currentData()
            words = self.query.lower().split()
            shown = 0
            for haystack, tags, line in rows:
                match = all(word in haystack for word in words) and (not self.only or self.only in tags)
                line.setVisible(match)
                shown += match
            heading.setText(_("Games · {total}").format(total=len(rows)) if shown == len(rows)
                            else _("Games · {shown} of {total}").format(shown=shown, total=len(rows)))
            nothing.setVisible(not shown)

        # The rows go into the card before they are filtered: showing one with no parent makes a window of it
        box = card(heading, nothing, *[line for _, _, line in rows], spacing=14)

        def filtered(*_args):
            filter_rows(box, narrow)

        search.textChanged.connect(filtered)
        only.currentIndexChanged.connect(filtered)
        filtered()
        self.add(box)

    def drafts(self):
        # Games you played enough for an entry, while drafting is on, until you send, save or dismiss each one
        if not self.host.prefs["game_list_drafts"]:
            return
        waiting = gamelist.to_report()
        if not waiting:
            return
        rows = []
        for record in waiting:
            package, api = record["package"], record["api"]
            listed = gamelist.entry(package)
            name = listed["name"] if listed else app_name(package)
            crashes = record.get("crashes", 0)
            played_for = gamelist.duration(record.get("seconds", 0))
            android = gamelist.android_name(api)
            if not crashes:
                seen = _("Played {duration} on {android}  ·  no crashes seen").format(
                    duration=played_for, android=android)
            else:
                seen = ngettext("Played {duration} on {android}  ·  {count} crash",
                                "Played {duration} on {android}  ·  {count} crashes",
                                crashes).format(duration=played_for, android=android, count=crashes)
            words = column(label(name, "Subheading"), label(package, "Small"), label(seen, "Small"), spacing=2)
            dismiss = button(_("Dismiss"), lambda _=False, p=package, a=api: self.dismiss_draft(p, a), kind="secondary")
            draft = button(_("Draft it…"), lambda _=False, p=package, a=api, n=name, r=record:
                           self.host.share_to_game_list(a, p, n, r))
            line = row(avatar(instances.initials(name), "raised"), words, dismiss, draft, spacing=10)
            line.layout().setStretchFactor(words, 1)
            rows.append(line)
        self.add(card(label(_("Played here, not on the list · {count}").format(count=len(rows)), "Section"),
                      label(_("Androidbox drafts an entry from what it saw while you played. Check it before you "
                              "send it."), "Muted", wrap=True), *rows, spacing=12))

    def dismiss_draft(self, package, api):
        gamelist.mark(package, api, "done")
        self.refresh()

    def game_row(self, controller, entry, here):
        host = self.host
        package = entry["package"]
        api = controller.instance.api if controller else None
        verdict = label(gamelist.summary(entry, api), "Small")
        tone = {"yes": "green", "partly": "yellow", "no": "red"}[entry["works"]]
        styled(verdict, lambda widget: widget.setStyleSheet(f"color: {COLORS[tone]};"))
        lines = [label(entry["name"], "Subheading"),
                 label(_("{package}  ·  installed").format(package=package) if here else package, "Small"), verdict]
        if entry.get("notes"):
            lines.append(label(entry["notes"], "Muted", wrap=True))
        suggested = gamelist.instance_summary(entry)
        if suggested:
            lines.append(label(_("Suggested instance: {summary}").format(summary=suggested), "Small"))
        words = column(*lines, spacing=2)
        actions = []
        if suggested:
            actions.append(button(_("New instance for it"), lambda: host.create_for_game(package), kind="secondary"))
        if entry.get("fps") or entry.get("controls"):
            actions.append(button(_("Use setup"), lambda: host.use_game_setup(controller, package), kind="secondary"))
        if controller and controller.on and here:
            actions.append(button(_("Open"), lambda: (controller.launch(package), host.show_page("screen"))))
        elif controller and controller.on and installer.has_playstore(controller.instance.api) \
                and entry["works"] != "no":
            actions.append(button(_("Google Play"), lambda: host.open_in_play(controller, package)))
        line = row(avatar(instances.initials(entry["name"]), "raised"), words, *actions, spacing=10)
        line.layout().setStretchFactor(words, 1)
        return line

    def apps_loaded(self, controller, found):
        controller.apps = found
        if self.host.page == "gamelist":
            self.refresh()

    def fetch(self):
        if self.fetching:
            return
        self.fetching = True

        def done(_):
            self.fetching = False
            if self.host.page == "gamelist":
                self.refresh()

        def failed(_error):
            self.fetching = False
            self.host.toast(_("Couldn't read the game list from GitHub. The copy you have is kept"), "bad")
            if self.host.page == "gamelist":
                self.refresh()

        self.host.run(lambda: gamelist.download(), done, failed)
        if self.host.page == "gamelist":
            self.refresh()


class SetupPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.setObjectName("Page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.host = host
        self.packages = []
        self.licenses = {}
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box = QFrame()
        box.setObjectName("Card")
        box.setFixedWidth(480)
        layout.addWidget(box)
        inner = QVBoxLayout(box)
        inner.setContentsMargins(32, 32, 32, 28)
        inner.setSpacing(12)
        inner.addWidget(avatar(ICONS["screen"], "accent", 64, glyph=True),
                        alignment=Qt.AlignmentFlag.AlignHCenter)
        self.title = label(_("Welcome to Androidbox"), "Heading")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text = label(_("Androidbox downloads the official Android emulator and {image} with "
                            "Google Play, straight from Google.").format(image=installer.IMAGE_NAME),
                          "Muted", wrap=True)
        self.text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail = label(_("Checking download size…"), "Small")
        self.detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bar = Bar(8)
        self.bar.hide()
        self.action = button(_("Download and install"), self.install, size="large")
        self.action.setEnabled(False)
        self.legal = button(_("Android SDK License"), self.show_license, kind="link")
        self.legal.hide()
        self.mirrors = button(_("Slow or blocked? Use a mirror"), lambda: self.host.edit_mirrors(self.retry),
                              kind="link")
        for widget in (self.title, self.text, self.detail, self.bar):
            inner.addWidget(widget)
        inner.addSpacing(8)
        inner.addWidget(self.action)
        inner.addWidget(self.legal, alignment=Qt.AlignmentFlag.AlignHCenter)
        inner.addWidget(self.mirrors, alignment=Qt.AlignmentFlag.AlignHCenter)

    def begin(self, error=None):
        self.bar.hide()
        self.action.setText(_("Download and install"))
        self.action.setEnabled(False)
        self.detail.setText(error or _("Checking download size…"))
        styled(self.detail, lambda widget: widget.setStyleSheet(f"color: {COLORS['red']};" if error else ""))
        self.host.run(installer.resolve, self.ready, self.offline)

    def ready(self, result):
        self.packages, self.licenses = result
        missing = [package for package in self.packages if not package.installed]
        size = sum(package.size for package in missing) / 1e9
        if self.detail.styleSheet() == "":
            self.detail.setText(_("{size:.1f} GB, one-time download. By continuing you accept the license below.").format(
                size=size))
        self.action.setEnabled(True)
        self.legal.show()

    def offline(self, error):
        self.detail.setText(_("Couldn't reach Google. Check your internet connection."))
        styled(self.detail, lambda widget: widget.setStyleSheet(f"color: {COLORS['red']};"))
        self.action.setText(_("Try again"))
        self.action.setEnabled(True)
        self.action.clicked.disconnect()
        self.action.clicked.connect(self.retry)

    def retry(self):
        self.action.clicked.disconnect()
        self.action.clicked.connect(self.install)
        self.begin()

    def show_license(self):
        show_text(self.host.dialog_parent(), _("Android SDK License"), "\n\n".join(self.licenses.values()))

    def install(self):
        missing = [package for package in self.packages if not package.installed]
        self.title.setText(_("Installing Android"))
        self.action.hide()
        self.legal.hide()
        self.mirrors.hide()
        self.bar.show()
        styled(self.detail, lambda widget: widget.setStyleSheet(""))
        last = [0.0]

        def progress(package, done, total, stage):
            now = time.monotonic()
            if now - last[0] >= 0.1 or done >= total:
                last[0] = now
                self.host.later(lambda: self.show_progress(missing.index(package), len(missing), package.label,
                                                           done, total, stage))

        self.host.run(lambda: installer.install(missing, progress), self.installed, self.failed)

    def show_progress(self, index, count, name, done, total, stage):
        if stage == "download":
            self.text.setText(_("Downloading {name}…").format(name=name))
            self.detail.setText(_("Step {step} of {count}  ·  {done:,.0f} of {total:,.0f} MB").format(
                step=index + 1, count=count, done=done / 1e6, total=total / 1e6))
        elif stage == "verify":
            self.text.setText(_("Verifying {name}…").format(name=name))
            self.detail.setText(_("Step {step} of {count}").format(step=index + 1, count=count))
        else:
            self.text.setText(_("Unpacking {name}…").format(name=name))
            self.detail.setText(_("Step {step} of {count}").format(step=index + 1, count=count))
        self.bar.set_fraction(done / max(total, 1))

    def installed(self, _):
        self.host.setup_finished()

    def failed(self, error):
        self.title.setText(_("Welcome to Androidbox"))
        self.action.show()
        self.mirrors.show()
        self.begin(_("Setup stopped: {error}").format(error=error))


class NoAccelerationPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.setObjectName("Page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box = card(avatar(ICONS["info"], "yellow", 64, glyph=True),
                   label(_("Turn on virtualization"), "Heading"),
                   label(_("Android needs Windows Hypervisor Platform. Turn it on in Windows Features, restart your "
                           "PC, then open Androidbox again.") if native.WINDOWS else
                         _("Android needs KVM. Turn on virtualization (SVM or VT-x) in the BIOS, and make sure your "
                           "user can open /dev/kvm: add yourself to the kvm group, sign in again, then open "
                           "Androidbox again."), "Muted", wrap=True),
                   *([button(_("Open Windows Features"), lambda: subprocess.Popen(["OptionalFeatures.exe"]),
                             size="large")] if native.WINDOWS else []),
                   button(_("Check again"), host.check_acceleration, kind="secondary", size="large"))
        box.setFixedWidth(460)
        layout.addWidget(box)
