import json
import re
import subprocess
import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractSpinBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout,
                               QKeySequenceEdit, QLabel, QLineEdit, QMenu, QPlainTextEdit, QScrollArea, QSizePolicy,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from .. import i18n
from . import localization
from .. import VERSION, claude, diagnostics, gamelist, installer, instances, keymap, macros, native, paths, profiles, system, vision
from .controller import plural, volume_text
from .inspector import Inspector
from .phone import PhoneView
from . import theme
from .theme import COLORS, ICONS
from .tools import ToolRail
from .widgets import (Modal, Toggle, avatar, button, card, column, confirm, divider, glyph_css, label, recolor,
                      row, styled)

MODIFIER_KEY = "Win" if native.WINDOWS else "Super"
LINUX_SHORTCUTS = "" if native.WINDOWS else (
    i18n.t(" Your desktop may ask you to allow it first. On desktops without a way for programs to listen for shortcuts, "
    "it needs you in the input group."))
STATES = {"on": i18n.t("Running"), "booting": i18n.t("Starting…"), "stopping": i18n.t("Shutting down…"), "crashed": i18n.t("Stopped unexpectedly")}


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
        localization.set_text(self.status, text)
        self.bar.set_fraction(fraction)

    def done(self, title, text):
        self.finished = True
        self.close_modal()
        modal = Modal(self.parentWidget(), title, text)
        modal.action("OK")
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
    words = column(label(title, "Subheading"), label(text, "Small", wrap=True), spacing=2)
    line = QWidget()
    layout = QHBoxLayout(line)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(24)
    layout.addWidget(words, 1)
    layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
    line.search_words = (title, text)
    line.setProperty("search", f"{title} {text}".lower())
    line.search_title = title
    line.setProperty("title", title)
    return line


def pair(title, text):
    line = QWidget()
    layout = QHBoxLayout(line)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(16)
    heading = label(title, "Subheading")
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
        localization.add_item(combo, text, value)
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
    modal.action(i18n.t("Close"))
    return modal.open()


def menu_button(actions):
    more = QToolButton()
    localization.set_text(more, ICONS["more"])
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
            localization.add_action(menu, text, action)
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
            title, text = i18n.t("Open in its own window"), i18n.t('{name} is showing in a separate window.').format(name=controller.instance.name)
        elif state == "booting":
            title, text = i18n.t("Starting Android…"), i18n.t("This takes a few seconds, or up to a minute on the very first start.")
        elif state == "stopping":
            title, text = i18n.t("Shutting down…"), i18n.t("Android is saving its state so it resumes quickly next time.")
        elif state == "crashed" and controller.boot_failed:
            title, text = i18n.t("Android didn't finish starting"), (i18n.t("It was still starting after several minutes, so "
                                                             "Androidbox stopped it. Save diagnostics and attach "
                                                             "them to an issue on GitHub so it can be looked into."))
            reason = self.crash_reason(controller.instance)
            if reason:
                text = i18n.t("{title}. {advice}").format(title=i18n.t(reason[0]), advice=i18n.t(reason[1]))
        elif state == "crashed":
            title, text = i18n.t("Android stopped unexpectedly"), i18n.t("The log may say why. Starting again usually fixes it.")
            reason = self.crash_reason(controller.instance)
            if reason:
                text = i18n.t("{title}. {advice}").format(title=i18n.t(reason[0]), advice=i18n.t(reason[1]))
        elif state == "on":
            title, text = i18n.t("Connecting…"), i18n.t("Android is running. Connecting to its screen.")
        else:
            title, text = i18n.t("Android is off"), i18n.t("Start it to use your apps and games. Drop APK files here to install them.")
        localization.set_text(self.title, title)
        localization.set_text(self.text, text)
        # A different tip each day, only where there is room for one
        localization.set_text(self.tip, i18n.t('Tip: {value}').format(value=TIPS[time.localtime().tm_yday % len(TIPS)]) if state in ("off", "crashed")
                         and not popped else "")
        busy = state in ("booting", "stopping", "on") and not popped
        self.bar.setVisible(busy)
        if busy:
            self.bar.timer.start()
        else:
            self.bar.timer.stop()
        recolor(self.badge, "danger" if state == "crashed" and not popped else "surface")
        if popped:
            self.actions.addWidget(button(i18n.t("Bring it back"), self.host.toggle_popout, size="large"))
        elif state in ("off", "crashed"):
            self.actions.addWidget(button(i18n.t("Start Android"), controller.start, size="large"))
        if state == "crashed" and not popped:
            self.actions.addWidget(button(i18n.t("Open log"), controller.open_log, kind="secondary", size="large"))
            self.actions.addWidget(button(i18n.t("Save diagnostics"), lambda: self.host.collect_diagnostics(controller),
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
        self.intro(i18n.t("Game controls"), i18n.t("Play with a keyboard, mouse or controller. Place controls on the screen and "
                                    "Androidbox touches there for you. Every game keeps its own layout."))
        package = controller.package if controller.on else None
        controls = keymap.load(package) if package else []
        current = label(package or i18n.t("Start Android and open a game to set up its controls."),
                        "Subheading" if package else "Muted", wrap=True)
        edit = button(i18n.t("Edit on screen"), self.host.edit_controls)
        edit.setEnabled(bool(package))
        clear = button(i18n.t("Clear"), lambda: self.clear_controls(package), kind="secondary")
        clear.setEnabled(bool(controls))
        load = button(i18n.t("Import…"), lambda: self.host.import_controls(package), kind="secondary")
        load.setEnabled(bool(package))
        share = button(i18n.t("Export…"), lambda: self.host.export_controls(package), kind="secondary")
        share.setEnabled(bool(controls))
        starters = button(i18n.t("Starter layouts"), kind="secondary")
        starters.setEnabled(bool(package))
        starter_menu = QMenu(starters)
        listed = gamelist.entry(package) if package and self.host.prefs["game_list"] else None
        if listed and listed.get("controls"):
            localization.add_action(starter_menu, i18n.t('From the game list  ·  {value}').format(value=plural(len(listed['controls']), 'control')), lambda: self.host.use_game_setup(None, package))
            starter_menu.addSeparator()
        for name, (what, _) in keymap.TEMPLATES.items():
            localization.add_action(starter_menu, i18n.t("{name}  ·  {what}").format(name=i18n.t(name), what=i18n.t(what)), lambda n=name: self.host.apply_template(package, n))
        starters.setMenu(starter_menu)
        hint = [label(i18n.t('The game list has a layout for {value}. Use it from Starter layouts.').format(value=listed['name']), "Muted",
                      wrap=True)] if listed and listed.get("controls") else []
        self.add(card(label(i18n.t("Current app"), "Section"), current, *hint, row(edit, clear, None, starters, load, share)))

        enabled = Toggle(prefs["game_controls"])
        enabled.toggled.connect(lambda on: self.host.set_pref("game_controls", on))
        hints = Toggle(prefs["show_hints"])
        hints.toggled.connect(lambda on: self.host.set_pref("show_hints", on))
        self.add(card(setting(i18n.t("Use game controls"), i18n.t("Turn this off to type normally in games that have controls."),
                              enabled), divider(),
                      setting(i18n.t("Show key hints"), i18n.t("Draw your controls on top of the game."), hints)))

        if controls:
            rows = [label(i18n.t("This game"), "Section")]
            rows += [pair(control.label(), control.describe()) for control in controls]
            self.add(card(*rows, spacing=8))

        kinds = [(i18n.t("Tap"), i18n.t("Click the screen while editing, then press a key or controller button")),
                 (i18n.t("Joystick"), i18n.t("Moves with WASD, the D-pad or the left stick. Select it and press four keys to "
                              "rebind")),
                 (i18n.t("Aim"), i18n.t("Shooter mode: its key locks the mouse, and moving the mouse turns the camera")),
                 (i18n.t("Look"), i18n.t("Like Aim, but only while you hold its key")),
                 (i18n.t("Fire and Scope"), i18n.t("Taps for the left and right mouse buttons while aiming")),
                 (i18n.t("Skill"), i18n.t("MOBA casting: hold the key, point with the mouse, release to cast")),
                 (i18n.t("Turbo"), i18n.t("Hold the key to tap the same spot rapidly")),
                 (i18n.t("Hold"), i18n.t("Press once to hold a spot down, again to let go. For sprint and auto-run")),
                 (i18n.t("Swipe"), i18n.t("One key performs a drag along an arrow you place")),
                 (i18n.t("Tilt"), i18n.t("Keys tip the device, like steering a wheel. For racing games. The left stick tilts too")),
                 (i18n.t("Macro"), i18n.t("One key plays a macro you recorded, and stops it if you press it again")),
                 (i18n.t("Zoom"), i18n.t("Hold Ctrl and scroll to pinch in and out, no setup needed"))]
        rows = [label(i18n.t("Controls you can add"), "Section")]
        rows += [pair(name, what) for name, what in kinds]
        self.add(card(*rows, spacing=8))

        tips = [i18n.t("Left-click taps, drag swipes, the scroll wheel scrolls"),
                i18n.t("Right-click goes Back, middle-click goes Home"),
                i18n.t("Controllers navigate Android too: A is Enter, B is Back, Start is Home"),
                i18n.t("Drop APK or XAPK files on the screen to install them")]
        self.add(card(label(i18n.t("Mouse, keyboard and controller"), "Section"),
                      *[label(f"•  {tip}", "Muted") for tip in tips], spacing=6))

    def clear_controls(self, package):
        keymap.save(package, [])
        self.host.controls_changed()


class MacrosPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host

    def refresh(self, controller):
        self.clear()
        self.intro(i18n.t("Macros"), i18n.t("Record taps, swipes and key presses once, then replay them as often as you like. "
                             "Macros belong to your profile, so they follow it to every instance and PC."))
        if controller.recording_macro:
            record = button(i18n.t("Stop recording"), self.host.toggle_macro, kind="danger")
        else:
            record = button(i18n.t("Record a macro"), self.host.record_macro)
        self.add(row(record, None))
        saved = macros.load()
        if not saved:
            self.add(card(label(i18n.t("No macros yet. Record one, and it shows up here."), "Muted")))
            return
        rows = [label(i18n.t("Saved"), "Section")]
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
        size = f" · {display[0]}×{display[1]}" if display else ""
        stats = label(i18n.t('{value:.1f} seconds · {value2} actions{size}').format(
                value=macro['duration'],
                value2=len(macro['events']),
                size=size), "Small")
        if controller.playing == name:
            actions = [button(i18n.t("Stop"), controller.stop_macro, kind="danger")]
        else:
            actions = [button(i18n.t("Play"), lambda: self.play(controller, macro))]
        actions.append(button(i18n.t("Edit steps"), lambda: MacroEditor(self.host.dialog_parent(), controller, name).open(),
                              kind="secondary"))
        actions.append(button(i18n.t("Delete"), lambda: self.delete(controller, name), kind="secondary"))
        speed = choice([(f"{value:g}×", value) for value in macros.SPEEDS], macro.get("speed", 1.0))
        speed.setMinimumWidth(90)
        speed.currentIndexChanged.connect(lambda: controller.update_macro(name, speed=speed.currentData()))
        repeat = choice([(i18n.t(text), count) for count, text in macros.LOOPS], macro.get("loops", 1))
        repeat.setMinimumWidth(150)
        repeat.currentIndexChanged.connect(lambda: controller.update_macro(name, loops=repeat.currentData()))
        wait = choice([(i18n.t("{gap:g} s").format(gap=gap) if gap else i18n.t("No wait"), gap) for gap in macros.GAPS], macro.get("gap", 0.3))
        wait.setMinimumWidth(110)
        wait.currentIndexChanged.connect(lambda: controller.update_macro(name, gap=wait.currentData()))
        hotkey = QKeySequenceEdit(QKeySequence(macro.get("hotkey", "")))
        hotkey.setMaximumSequenceLength(1)
        hotkey.setClearButtonEnabled(True)
        hotkey.setFixedWidth(150)
        hotkey.editingFinished.connect(lambda: self.set_hotkey(controller, name, hotkey.keySequence().toString()))
        anywhere = Toggle(macro.get("global", False))
        anywhere.toggled.connect(lambda on: self.set_anywhere(controller, name, on))
        how = row(label(i18n.t("Speed"), "Small"), speed, label(i18n.t("Repeat"), "Small"), repeat, label(i18n.t("Wait between"), "Small"),
                  wait, None, spacing=10)
        keys = row(label(i18n.t("Hotkey"), "Small"), hotkey, label(i18n.t("Works in any program"), "Small"), anywhere, None, spacing=10)
        hint = label(i18n.t(
                'Press the hotkey on the screen to play or stop. To use it from any program, turn on Works in '
                'any program and include Ctrl, Alt, Shift or {MODIFIER_KEY}, like Ctrl+1.').format(
                MODIFIER_KEY=MODIFIER_KEY), "Small", wrap=True)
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
        macros.delete(name)
        controller.macros_changed.emit()


TIPS = [
    i18n.t("Press Ctrl+K to search every page, setting, action and saved state."),
    i18n.t("Save the state of an instance before a risky level, and come back to it in a few seconds."),
    i18n.t("Keep a game running: Androidbox opens it again if it closes or crashes."),
    i18n.t("Drop an APK, XAPK or APKS file on this window to install it."),
    i18n.t("Open an instance in its own window, or tile several side by side from All instances."),
    i18n.t("Record a macro with Ctrl+Shift+M and give it a hotkey that works in any program."),
    i18n.t("Slow an instance's network to 3G or EDGE to see how an app copes with a bad signal."),
    i18n.t("Each game keeps its own controls, and its own frame rate if you give it one."),
]

# Shorter names for the jump chips, so the whole row fits
CHIP_NAMES = {
    "Saved states": i18n.p("settings shortcut", "States"),
    "Troubleshooting": i18n.p("settings shortcut", "Fixes"),
    "Danger zone": i18n.p("settings shortcut", "Danger"),
    "Performance": i18n.p("settings shortcut", "Performance"),
    "Extras": i18n.p("settings shortcut", "Extras"),
    "Automation": i18n.p("settings shortcut", "Automation"),
    "Keep": i18n.p("settings shortcut", "Keep"),
}


class SettingsPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.sections = []

    def add_finder(self):
        # A search box that narrows the settings as you type, and a chip per section that jumps to it
        self.sections = []
        for index in range(self.body.count()):
            frame = self.body.itemAt(index).widget()
            heading = frame.findChild(QLabel, "Section") if frame and frame.objectName() == "Card" else None
            if heading:
                self.sections.append((localization.source(heading), frame))
        box = QLineEdit()
        localization.set_text(box, i18n.t("Search settings"), 'setPlaceholderText')
        box.setClearButtonEnabled(True)
        box.textChanged.connect(self.filter)
        self.box = box
        chips = [button(CHIP_NAMES.get(name.source if isinstance(name, i18n.Message) else name, name), lambda _=False, frame=frame: self.ensureWidgetVisible(frame, 0, 16),
                        kind="chip") for name, frame in self.sections]
        self.chips = column(box, row(*chips, None, spacing=6), spacing=10)
        self.body.insertWidget(2, self.chips)

    def search(self, text):
        localization.set_text(self.box, text)
        self.verticalScrollBar().setValue(0)

    def titles(self):
        return [getattr(widget, "search_title", widget.property("title")) for _, frame in self.sections
                for widget in frame.findChildren(QWidget) if widget.property("title")]

    def filter(self, text):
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
        self.clear()
        host = self.host
        instance = controller.instance
        self.intro(i18n.t("Settings"), i18n.t(
                'Settings for {name}, which runs {android}. Hardware changes apply the next time it starts.').format(
                name=instance.name,
                android=i18n.t(instance.android)))

        name = QLineEdit(instance.name)
        name.setMaxLength(32)
        name.editingFinished.connect(lambda: host.rename(controller, name.text()))
        self.add(card(label(i18n.t("Name"), "Section"), name))
        if instance.real:
            self.phone_settings(controller)
            return

        cores = choice([(i18n.n("{count} core", "{count} cores", count), count) for count in system.core_options(instance.cores)], instance.cores)
        memory = choice([(i18n.t("{size} GB").format(size=size // 1024) if size % 1024 == 0 else i18n.t("{size:.1f} GB").format(size=size / 1024), size)
                         for size in system.memory_options(instance.ram)], instance.ram)
        shown = [(i18n.t("{preset}  ·  {width}×{height}").format(preset=i18n.t(preset), width=width, height=height), preset)
                 for preset, (width, height, _) in instances.RESOLUTIONS.items()]
        if instance.resolution == "Custom":
            shown.append((i18n.t('Custom  ·  {width}×{height}  ·  {density} dpi').format(
                    width=instance.width,
                    height=instance.height,
                    density=instance.density), "Custom"))
        display = choice([*shown, (i18n.t("Custom…"), "custom")], instance.resolution)
        rate = choice([(f"{fps} FPS", fps) for fps in instances.FRAME_RATES], instance.fps)
        graphics = choice([(i18n.t(name), key) for key, name in instances.GPU_MODES.items()], instance.gpu_mode)
        disk = choice([(i18n.t("{size} GB").format(size=size), size) for size in sorted({*instances.DISK_SIZES, instance.disk})], instance.disk)
        limits = sorted({*instances.CPU_LIMITS, instance.cpu_limit} - {0})
        limit = choice([(i18n.t("No limit"), 0), *((i18n.t('{percent}% of this PC').format(percent=percent), percent) for percent in limits)],
                       instance.cpu_limit)
        limit.currentIndexChanged.connect(lambda: controller.set_cpu_limit(limit.currentData()))
        cores.currentIndexChanged.connect(lambda: host.set_hardware(controller, cores=cores.currentData()))
        memory.currentIndexChanged.connect(lambda: host.set_hardware(controller, ram=memory.currentData()))
        display.currentIndexChanged.connect(lambda: host.pick_display(controller, display.currentData()))
        rate.currentIndexChanged.connect(lambda: host.set_hardware(controller, fps=rate.currentData()))
        graphics.currentIndexChanged.connect(lambda: host.set_hardware(controller, gpu=graphics.currentData()))
        disk.currentIndexChanged.connect(lambda: host.set_storage(controller, disk.currentData()))
        restart = []
        if controller.state in ("on", "booting"):
            restart = [divider(), row(label(i18n.t("Restart Android to use new hardware settings."), "Muted"), None,
                                      button(i18n.t("Restart"), controller.restart, kind="secondary"))]
        notes = [label(note, "Muted", wrap=True) for note in instances.hardware_warnings(
            instance, host.instances, system.host_memory(), system.free_gigabytes(instance.folder))]
        self.add(card(label(i18n.t("Performance"), "Section"), *notes,
                      setting(i18n.t("Processor"), i18n.t("More cores help heavy games."), cores), divider(),
                      setting(i18n.t("Processor limit"), i18n.t("The most of your PC's processor this instance may use, so "
                                                 "several running together leave room for everything else. "
                                                 "Applies right away."), limit), divider(),
                      setting(i18n.t("Memory"), i18n.t("4 GB suits most apps and games."), memory), divider(),
                      setting(i18n.t("Display"), i18n.t("Tablet runs in landscape, which most games prefer."), display), divider(),
                      setting(i18n.t("Frame rate"), i18n.t("Higher is smoother in games that support it, and uses more power."),
                              rate), divider(),
                      setting(i18n.t("Graphics"), i18n.t("Your graphics card is fastest. If Android crashes while starting, try "
                                          "Automatic, then Software."), graphics), divider(),
                      setting(i18n.t("Storage"), i18n.t("Room for apps and games. Big games need 64 GB or more. Changing it erases "
                                         "this instance's apps and data."), disk), *restart))

        eco = Toggle(instance.eco)
        eco.toggled.connect(controller.set_eco)
        muted = Toggle(instance.muted)
        muted.toggled.connect(controller.set_muted)
        autostart = Toggle(instance.autostart)
        autostart.toggled.connect(controller.set_autostart)
        webcam = Toggle(instance.camera)
        webcam.toggled.connect(lambda on: host.set_hardware(controller, camera=on))
        ads = Toggle(instance.block_ads)
        ads.toggled.connect(controller.set_block_ads)
        browser = button(i18n.t("Set up"), lambda: host.set_up_browser(controller), kind="secondary")
        proxy = QLineEdit(instance.proxy)
        localization.set_text(proxy, "host:port or socks5://host:port", 'setPlaceholderText')
        proxy.setMaximumWidth(260)
        proxy.editingFinished.connect(lambda: host.set_hardware(controller, proxy=proxy.text().strip()))
        proxy_test = button(i18n.t("Test"), lambda: host.test_proxy(proxy.text().strip()), kind="secondary")
        proxy_box = row(proxy, proxy_test)
        network = choice([(i18n.t(label_), key) for key, (label_, _, _) in instances.NETWORK_PROFILES.items()],
                         instance.network)
        network.currentIndexChanged.connect(lambda: controller.set_network(network.currentData()))
        self.add(card(label(i18n.t("Extras"), "Section"),
                      setting(i18n.t("Eco mode"), i18n.t("Draws fewer frames and lowers Android's CPU priority. Good for "
                                          "idle games running in the background."), eco), divider(),
                      setting(i18n.t("Mute"), i18n.t(
                              "Silences this instance's media and notification sounds, so a game in the "
                              'background stays quiet. {value}.').format(
                              value=volume_text(controller.volume))
                              if controller.on and controller.volume else
                              i18n.t("Silences this instance's media and notification sounds, so a game in the "
                              "background stays quiet."), muted), divider(),
                      setting(i18n.t("Start with Androidbox"), i18n.t(
                              'Starts this instance whenever Androidbox opens, including when {SIGN_IN_NAME} '
                              'starts it.').format(
                              SIGN_IN_NAME=i18n.t(system.SIGN_IN_NAME)), autostart), divider(),
                      setting(i18n.t("Webcam"), i18n.t("Lets Android apps use your PC's webcam as their camera. Applies the "
                                        "next time Android starts."), webcam), divider(),
                      setting(i18n.t("Block ads"), i18n.t("Blocks ad networks inside apps and games. It can't remove ads that "
                                           "come from the same servers as the content, like YouTube's."), ads),
                      divider(),
                      setting(i18n.t("Ad-free browser"), i18n.t("Installs Firefox and uBlock Origin, which blocks ads on every "
                                                 "website, YouTube included."), browser), divider(),
                      setting(i18n.t("Network proxy"), "Routes all of this instance's traffic through a proxy: "
                                               "host:port or user:pass@host:port for HTTP, or "
                                               "socks5://user:pass@host:port for SOCKS5. "
                                               "Good for giving each instance its own IP. Blank means none. "
                                               "Applies the next time Android starts.",
                              proxy_box), divider(),
                      setting(i18n.t("Network conditions"), i18n.t("Slows this instance's connection to what a phone would get, "
                                                    "to see how an app or game copes. Applies right away."),
                              network)))

        keep = QLineEdit(instance.keep_running)
        localization.set_text(keep, "com.example.game", 'setPlaceholderText')
        keep.setMaximumWidth(260)
        keep.editingFinished.connect(lambda: host.set_automation(controller, keep_running=keep.text().strip()))
        times = {}
        for key in ("start_at", "stop_at"):
            field = QLineEdit(getattr(instance, key))
            localization.set_text(field, "08:30", 'setPlaceholderText')
            field.setMaximumWidth(120)
            field.editingFinished.connect(lambda key=key, field=field: host.set_time(controller, key, field.text()))
            times[key] = field
        group = QLineEdit(instance.group)
        localization.set_text(group, i18n.t("Farm"), 'setPlaceholderText')
        group.setMaxLength(32)
        group.setMaximumWidth(200)
        group.editingFinished.connect(lambda: host.set_group(controller, group.text()))
        self.add(card(label(i18n.t("Automation"), "Section"),
                      setting(i18n.t("Group"), i18n.t("Instances with the same group start and stop together, from All "
                                       "instances or with androidbox start --group. Blank means none."), group),
                      divider(),
                      setting(i18n.t("Keep a game running"), i18n.t("Opens this game again whenever it closes or crashes, which "
                                                     "suits idle and farming games. Use its package name, shown on "
                                                     "the Apps page. Blank means off."), keep), divider(),
                      setting(i18n.t("Start every day at"), i18n.t("Androidbox starts this instance at this time, 24-hour like "
                                                    "08:30. It has to be open, in the tray is fine. Blank means "
                                                    "never."), times["start_at"]), divider(),
                      setting(i18n.t("Stop every day at"), i18n.t("Shuts this instance down at this time. Blank means never."),
                              times["stop_at"])))

        saved = controller.emulator.snapshots()
        states = choice([(name, name) for name in saved] or [(i18n.t("None saved yet"), "")], saved[0] if saved else "")
        states.setEnabled(bool(saved))
        load = button(i18n.t("Load"), lambda: host.load_snapshot(controller, states.currentData()), kind="secondary")
        load.setEnabled(bool(saved))
        remove = button(i18n.t("Delete"), lambda: host.delete_snapshot(controller, states.currentData()), kind="secondary")
        remove.setEnabled(bool(saved))
        take = button(i18n.t("Save…"), lambda: host.save_snapshot(controller), kind="secondary")
        self.add(card(label(i18n.t("Saved states"), "Section"),
                      setting(i18n.t("Save the current state"), i18n.t("Keeps this instance exactly as it is, apps, data and "
                                                        "screen, so you can come back to this moment. Android has "
                                                        "to be running."), take), divider(),
                      setting(i18n.t("Go back to a saved state"), i18n.t("Loads one you saved earlier. Anything done since is "
                                                          "lost."), row(states, load, remove))))

        preset = button(i18n.t("Save…"), lambda: host.save_preset(controller), kind="secondary")
        backup = button(i18n.t("Back up"), lambda: host.back_up(controller), kind="secondary")
        self.add(card(label(i18n.t("Keep"), "Section"),
                      setting(i18n.t("Save as a preset"), i18n.t("Keeps this instance's processor, memory, display, frame rate and "
                                                  "extras in your profile, so a new instance can start the same way "
                                                  "on any PC that uses it."), preset), divider(),
                      setting(i18n.t("Back up this instance"), i18n.t("Saves its apps, data and settings to one file you can "
                                                       "restore from All instances."), backup)))

        redownload = button(i18n.t("Redownload"), lambda: host.redownload_image(controller), kind="secondary")
        diagnose = button(i18n.t("Save…"), lambda: host.collect_diagnostics(controller), kind="secondary")
        self.add(card(label(i18n.t("Troubleshooting"), "Section"),
                      setting(i18n.t("Diagnostics"), i18n.t("Saves Android's log, this instance's settings and a plain summary of "
                                             "anything that looks wrong, such as an ARM translator crash, to one "
                                             "zip. Useful to attach to a bug report."), diagnose), divider(),
                      setting(i18n.t("{android} image").format(android=i18n.t(instance.android)), i18n.t("Gets this instance's Android system image from Google "
                                                            "again. Worth trying if Android reports it isn't Play "
                                                            "Protect certified, or otherwise seems broken."),
                              redownload)))

        reset = button(i18n.t("Factory reset"), lambda: confirm(
            host.dialog_parent(), i18n.t("Factory reset"), i18n.t("Erase every app and all data on {name}? This can't be undone.").format(name=instance.name), i18n.t("Erase everything"), controller.factory_reset, danger=True), kind="danger")
        delete = button(i18n.t("Delete instance"), lambda: host.delete_instance(controller), kind="danger")
        self.add(card(label(i18n.t("Danger zone"), "Section"),
                      setting(i18n.t("Factory reset"), i18n.t("Erase all apps and data, like a new phone."), reset), divider(),
                      setting(i18n.t("Delete instance"), i18n.t("Remove this instance and everything in it."), delete)))
        self.add_finder()


    def phone_settings(self, controller):
        # A real phone keeps its own hardware, network, storage and system settings, so only what Androidbox
        # adds on top of it is here
        host = self.host
        instance = controller.instance
        autostart = Toggle(instance.autostart)
        autostart.toggled.connect(controller.set_autostart)
        wireless = ":" in instance.device
        self.add(card(label(i18n.t("Your phone"), "Section"),
                      label(i18n.t(
                              'Connected over {value} as {device}. Its screen is {width}×{height}. Start this '
                              'instance to show the phone here; stopping it only stops showing it, the phone '
                              'stays on.').format(
                              value='Wi-Fi' if wireless else 'USB',
                              device=instance.device,
                              width=instance.width,
                              height=instance.height), "Muted", wrap=True),
                      divider(),
                      setting(i18n.t("Start with Androidbox"), i18n.t("Shows the phone whenever Androidbox opens, if it's "
                                                       "connected."), autostart)))
        separate = Toggle(instance.separate_screen)
        separate.toggled.connect(controller.set_separate_screen)
        self.add(card(label(i18n.t("Separate screen"), "Section"),
                      setting(i18n.t("Run games on a separate screen"), i18n.t("Androidbox shows the game on a second screen of its "
                                                                "own, so you can use your phone for other things "
                                                                "while you play. The app that's open when you turn "
                                                                "this on moves over. Open other apps from the "
                                                                "taskbar at the bottom. Sound plays on both."),
                              separate), divider(),
                      label(i18n.t("Screenshots, recordings and keymaps follow the separate screen. Claude Code's "
                            "Androidbox tools still see the phone's own screen."), "Muted", wrap=True)))
        keep = QLineEdit(instance.keep_running)
        localization.set_text(keep, "com.example.game", 'setPlaceholderText')
        keep.setMaximumWidth(260)
        keep.editingFinished.connect(lambda: host.set_automation(controller, keep_running=keep.text().strip()))
        self.add(card(label(i18n.t("Automation"), "Section"),
                      setting(i18n.t("Keep a game running"), i18n.t("Opens this game again on the phone whenever it closes or "
                                                     "crashes. Use its package name, shown on the Apps page. Blank "
                                                     "means off."), keep)))
        diagnose = button(i18n.t("Save…"), lambda: host.collect_diagnostics(controller), kind="secondary")
        self.add(card(label(i18n.t("Troubleshooting"), "Section"),
                      label(i18n.t("If the screen stays black, unlock the phone and check that it still allows USB "
                            "debugging for this PC."),
                            "Muted", wrap=True), divider(),
                      setting(i18n.t("Diagnostics"), i18n.t("Saves the phone's log and a plain summary to one zip. Useful to "
                                             "attach to a bug report."), diagnose)))
        delete = button(i18n.t("Remove phone"), lambda: host.delete_instance(controller), kind="danger")
        self.add(card(label(i18n.t("Remove"), "Section"),
                      setting(i18n.t("Remove this phone"), i18n.t("Takes it off Androidbox's list. Nothing on the phone is "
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
                    localization.set_text(thumb, controller.instance.initials)
                usage = controller.usage
                localization.set_text(stats, i18n.t('{value:.0f}% CPU  ·  {value2:.1f} GB').format(value=usage[0], value2=usage[1]) if usage else "")
            except RuntimeError:
                # The card was rebuilt while this one was waiting to be updated
                continue

    def refresh(self):
        self.clear()
        host = self.host
        self.intro(i18n.t("Instances"), i18n.t("Run several Androids side by side. Each has its own apps, accounts and settings."))
        running = any(c.state not in ("off", "crashed") for c in host.controllers.values())
        stop_all = button(i18n.p("instances toolbar", "Stop all"), host.stop_all, kind="secondary")
        stop_all.setEnabled(running)
        start_all = button(i18n.p("instances toolbar", "Start all"), host.start_all, kind="secondary")
        start_all.setEnabled(any(c.state in ("off", "crashed") for c in host.controllers.values()))
        tile = button(i18n.p("instances toolbar", "Side by side"), host.arrange, kind="secondary")
        tile.setEnabled(any(c.on for c in host.controllers.values()))
        groups = []
        if host.groups():
            groups = [button(i18n.t("Groups"), kind="secondary")]
            menu = QMenu(groups[0])
            for number, group in enumerate(host.groups()):
                if number:
                    menu.addSeparator()
                localization.add_action(menu, i18n.t('Start {group}').format(group=group), lambda g=group: host.start_group(g))
                localization.add_action(menu, i18n.t('Stop {group}').format(group=group), lambda g=group: host.stop_group(g))
            groups[0].setMenu(menu)
        self.add(row(button(i18n.p("instances toolbar", "New instance"), host.new_instance, kind="secondary" if host.controllers else None),
                     button(i18n.p("instances toolbar", "Connect your phone"), host.connect_phone, kind="secondary"),
                     button(i18n.p("instances toolbar", "Restore a backup"), host.restore_backup, kind="secondary"), tile, start_all, stop_all,
                     *groups, None))
        tiles = []
        self.live = []
        for controller in host.controllers.values():
            instance = controller.instance
            color = COLORS["green"] if controller.state == "on" else COLORS["faint"]
            thumb = localization.text_widget(QLabel, instance.initials)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            thumb.setFixedSize(66, max(66, round(66 * instance.height / instance.width)))
            styled(thumb, lambda widget: widget.setStyleSheet(
                f"background: {COLORS['input']}; border-radius: 8px; color: {COLORS['faint']}; font-size: 18pt;"))
            stats = label("", "Small")
            self.live.append((controller, thumb, stats))
            words = column(label(instance.name, "Subheading"),
                           label(f"<span style='color:{color}'>●</span>  {STATES.get(controller.state, i18n.t('Off'))}",
                                 "Muted"),
                           label(f"{instance.android}  ·  {instance.width}×{instance.height}" if instance.real
                                 else i18n.t("{android}  ·  {resolution}").format(
                                         android=i18n.t(instance.android),
                                         resolution=i18n.t(instance.resolution)), "Small"),
                           label(i18n.t('Over {value}  ·  {device}').format(
                                   value='Wi-Fi' if ':' in instance.device else 'USB',
                                   device=instance.device)
                                 if instance.real else
                                 i18n.t('{cores} cores  ·  {value} GB  ·  {fps} FPS').format(
                                         cores=instance.cores,
                                         value=instance.ram // 1024,
                                         fps=instance.fps),
                                 "Small"), stats, spacing=2)
            if controller.state in ("off", "crashed"):
                power = button(i18n.t("Start"), controller.start)
            else:
                power = button(i18n.t("Stop"), controller.stop, kind="secondary")
                power.setEnabled(controller.state != "stopping")
            more = menu_button([
                (i18n.t("Open in its own window"), lambda c=controller: host.pop_out(c)),
                (i18n.t("Create desktop shortcut"), lambda c=controller: host.shortcut_for(c)),
                (i18n.t("Clone"), lambda c=controller: host.clone_instance(c)),
                (i18n.t("Back up"), lambda c=controller: host.back_up(c)),
                (None, None),
                (i18n.t("Delete"), lambda c=controller: host.delete_instance(c)),
            ])
            actions = row(power, button(i18n.t("Open"), lambda c=controller: host.select(c.instance.id), kind="secondary"),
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
            self.add(label(i18n.t('Your instances · {value}').format(value=len(tiles)), "Section"), grid)
            self.update_live()
        else:
            self.add(card(label(i18n.t("Start your first instance"), "Heading"),
                          label(i18n.t("An instance is a separate Android with its own apps, accounts and settings."),
                                "Muted", wrap=True),
                          row(button(i18n.p("instances toolbar", "New instance"), host.new_instance), None)))

        sync = Toggle(host.prefs["sync_input"])
        sync.toggled.connect(lambda on: host.set_pref("sync_input", on))
        fps = Toggle(host.prefs["show_fps"])
        fps.toggled.connect(lambda on: host.set_pref("show_fps", on))
        compact = Toggle(host.prefs["compact_tools"])
        compact.toggled.connect(lambda on: host.set_pref("compact_tools", on))
        language = choice([(i18n.t("System language"), "system"), ("English", "en"), ("Русский", "ru")],
                          host.prefs["language"])
        language.setObjectName("InterfaceLanguage")
        language.currentIndexChanged.connect(lambda: host.set_language(language.currentData()))
        look = choice(theme.NAMES, host.prefs["theme"])
        look.currentIndexChanged.connect(lambda _, box=look: host.set_theme(box.currentData(), box))
        updates = Toggle(host.prefs["check_updates"])
        updates.toggled.connect(lambda on: host.set_pref("check_updates", on))
        automatic = Toggle(host.prefs["auto_update"] and system.can_update())
        automatic.setEnabled(system.can_update())
        automatic.toggled.connect(lambda on: host.set_pref("auto_update", on))
        check_now = button(i18n.t("Check now"), host.check_now, kind="secondary")
        shared_list = Toggle(host.prefs["game_list"])
        drafts = Toggle(host.prefs["game_list_drafts"])
        drafts.setEnabled(host.prefs["game_list"])
        shared_list.toggled.connect(lambda on: (host.set_pref("game_list", on), drafts.setEnabled(on)))
        drafts.toggled.connect(lambda on: host.set_pref("game_list_drafts", on))
        access = Toggle(host.prefs["claude_access"])
        access.toggled.connect(lambda on: host.set_pref("claude_access", on))
        self.add(card(label(i18n.t("Everywhere"), "Section"),
                      setting(i18n.t("Interface language"),
                              i18n.t("Changes the language of Androidbox. Android keeps its own language."), language),
                      divider(),
                      setting(i18n.t("Sync input"), i18n.t("Mirror taps and keys from the instance you're using to every other "
                                            "running instance. Best when they use the same display setting."), sync),
                      divider(),
                      setting(i18n.t("Show FPS and system use"), i18n.t("Show frames per second in the corner of the screen, with how "
                                                         "much processor and memory the emulator is using."), fps),
                      divider(),
                      setting(i18n.t("Compact toolbar"), i18n.t("Make the row of tool buttons under the screen smaller."),
                              compact), divider(),
                      setting(i18n.t("Theme"), i18n.t("Classic is the default. Glitch matches wolklaw.dev: indigo, mint, sharp "
                                       "corners and a magenta and cyan split that tears now and then. It changes "
                                       "straight away."), look), divider(),
                      setting(i18n.t("Check for updates"), i18n.t(
                              "You're on Androidbox {VERSION}. Androidbox asks GitHub when it starts, and every "
                              'few hours while it runs, whether a newer version is out.').format(
                              VERSION=VERSION) + ("" if system.can_update() else
                                                   i18n.t(" It only tells you: this copy can't replace itself. On SparkOS "
                                                   "a new version arrives with the system's own updates.")),
                              updates), divider(),
                      setting(i18n.t("Download updates automatically"), i18n.t("Fetches a new version in the background and checks "
                                                                "it against GitHub's checksum. Androidbox then asks "
                                                                "before restarting to install it, so it never "
                                                                "restarts on its own.") + ("" if system.can_update() else
                                                                (i18n.t(" Only the installed app can do this.") if native.WINDOWS else
                                                                 i18n.t(" Only a copy installed with install.sh, outside a "
                                                                 "read-only system folder, can do this."))),
                              automatic), divider(),
                      setting(i18n.t("Look for an update now"), i18n.t("Checks GitHub right away."), check_now), divider(),
                      setting(i18n.t("Game list"), i18n.t("Reads the shared list of how well games run from GitHub once a day, "
                                           "shows it on the Apps page and offers a game's setup the first time you "
                                           "open it. Nothing is sent."), shared_list), divider(),
                      setting(i18n.t("Draft game list entries as I play"), i18n.t("Off unless you turn it on. Notes how long each "
                                                                   "game you installed is in front and whether "
                                                                   "Android closes it with a crash, on this PC only. "
                                                                   "Once you've played a game the list doesn't cover "
                                                                   "for about 10 minutes, Androidbox offers its entry, "
                                                                   "filled in, for you to check and send on GitHub. "
                                                                   "Nothing is sent unless you send it."), drafts),
                      divider(),
                      setting(i18n.t("Let Claude Code control Android"), i18n.t("Lets Claude Code on this PC tap, type, take "
                                                                  "screenshots and install apps on your running "
                                                                  "instances to test them, as an MCP server or "
                                                                  "through a helper script in your Androidbox "
                                                                  "folder."), access)))

        tray = Toggle(host.prefs["close_to_tray"])
        tray.toggled.connect(lambda on: host.set_pref("close_to_tray", on))
        windows = Toggle(system.starts_with_windows())
        windows.toggled.connect(host.set_start_with_windows)
        boss = QKeySequenceEdit(QKeySequence(host.prefs["boss_key"]))
        boss.setMaximumSequenceLength(1)
        boss.setClearButtonEnabled(True)
        boss.setFixedWidth(170)
        boss.editingFinished.connect(lambda: host.set_boss_key(boss.keySequence().toString()))
        move = button(i18n.t("Move…"), host.move_files, kind="secondary")
        default_storage = host.prefs["default_storage_path"]
        choose_storage = button(i18n.t("Choose…"), host.choose_default_storage, kind="secondary")
        default_storage_default = button(i18n.t("Default"), host.clear_default_storage, kind="secondary")
        self.add(card(label(i18n.t("This PC"), "Section"),
                      setting(i18n.t("Keep running in the tray"), i18n.t("Closing the window hides Androidbox and leaves Android "
                                                          "running, so idle games keep going. Quit from the tray "
                                                          "icon."), tray), divider(),
                      setting(i18n.t("Start with Windows") if native.WINDOWS else i18n.t("Start when you sign in"),
                              i18n.t("Opens Androidbox in the tray when you sign in, and starts the "
                              "instances set to start with Androidbox."), windows), divider(),
                      setting(i18n.t("Boss key"), i18n.t(
                              'A shortcut that works in any program. It hides every Androidbox window and mutes '
                              'Android, and brings them back when you press it again. It needs Ctrl, Alt, Shift '
                              'or {MODIFIER_KEY} with a key.').format(
                              MODIFIER_KEY=MODIFIER_KEY) + LINUX_SHORTCUTS, boss),
                      divider(),
                      setting(i18n.t("Where Androidbox keeps its files"), i18n.t(
                              '{HOME}\nAndroid images, instances and profiles. Move them to another drive if this '
                              'one is running out of space.').format(HOME=paths.HOME), move), divider(),
                      setting(i18n.t("Default location for new instances"),
                              (default_storage or i18n.t("The same folder as Androidbox itself")) +
                              i18n.t("\nWhere a new instance's files go unless you pick somewhere else while creating it. "
                              "Good for keeping big games off a small system drive."),
                              row(choose_storage, default_storage_default)), divider(),
                      setting(i18n.t("Download mirrors"),
                              (i18n.n("{count} added", "{count} added", len(host.prefs["mirrors"])) if host.prefs["mirrors"] else i18n.t("Google only")) +
                              i18n.t("\nOther sources for Android images and tools when Google's servers are slow or "
                              "blocked. Downloads are still verified against their checksums."),
                              button(i18n.t("Edit…"), lambda: host.edit_mirrors(self.refresh), kind="secondary"))))

        shortcuts = [("F11", i18n.t("Full screen")), ("Ctrl+Shift+S", i18n.t("Screenshot")), ("Ctrl+Shift+R", i18n.t("Record the screen")),
                     ("Ctrl+Shift+K", i18n.t("Game controls on or off")), ("Ctrl+Shift+E", i18n.t("Edit game controls")),
                     ("Ctrl+Shift+M", i18n.t("Record a macro")), ("Ctrl+Shift+O", i18n.t("Rotate")),
                     ("Ctrl+Shift+W", i18n.t("Open in its own window")), (i18n.t("Esc"), i18n.t("Back in Android"))]
        lines = [row(label(keys, "Subheading"), label(what, "Muted"), None, spacing=16) for keys, what in shortcuts]
        for line in lines:
            line.layout().itemAt(0).widget().setFixedWidth(140)
        self.add(card(label(i18n.t("Keyboard shortcuts"), "Section"), *lines, spacing=6))


class ProfilePage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host

    def refresh(self):
        self.clear()
        host = self.host
        self.intro(i18n.t("Profile"), i18n.t("A profile keeps your game controls, macros, presets and preferences together. "
                              "Switch profiles to swap all of them at once, or sync one between PCs."))
        self.add(row(button(i18n.t("New profile"), host.new_profile),
                     button(i18n.t("Import a profile"), host.import_profile, kind="secondary"), None))
        current = profiles.active()
        rows = []
        for name in profiles.names():
            layouts, saved, presets = profiles.summary(name)
            detail = f"{plural(layouts, 'game layout')}  ·  {plural(saved, 'macro')}  ·  {plural(presets, 'preset')}"
            words = column(label(name, "Subheading"), label(detail, "Small"), spacing=2)
            if name == current:
                status = label(i18n.t("Active"), "Small")
                styled(status, lambda widget: widget.setStyleSheet(f"color: {COLORS['green']};"))
            else:
                status = button(i18n.t("Switch"), lambda n=name: host.switch_profile(n), kind="secondary")
            more = menu_button([
                (i18n.t("Rename"), lambda n=name: host.rename_profile(n)),
                (i18n.t("Duplicate"), lambda n=name: host.duplicate_profile(n)),
                (i18n.t("Export"), lambda n=name: host.export_profile(n)),
                (None, None),
                (i18n.t("Delete"), lambda n=name: host.delete_profile(n)),
            ])
            rows.append(row(avatar(instances.initials(name), "accent" if name == current else "raised"),
                            words, None, status, more, spacing=10))
        self.add(card(label(i18n.t('Your profiles · {value}').format(value=len(rows)), "Section"), *rows, spacing=12))
        self.add(self.sync_card())
        self.add(self.presets_card(current))

    def sync_card(self):
        host = self.host
        folder = profiles.sync_folder()
        intro = label(i18n.t("Pick a folder that OneDrive, Dropbox, Google Drive or Syncthing keeps up to date. Androidbox "
                      "stores your profiles there, so every PC using the same folder shares them. Androidbox never "
                      "uploads anything itself, and your instances and their apps stay on each PC."), "Muted", wrap=True)
        if not folder:
            return card(label(i18n.t("Sync between PCs"), "Section"), intro,
                        row(button(i18n.t("Choose a folder"), host.choose_sync_folder, kind="secondary"), None))
        lines = [label(i18n.t("Sync between PCs"), "Section"), intro, pair(i18n.t("Folder"), folder)]
        if profiles.sync_missing():
            warning = label(i18n.t("That folder isn't available right now, so Androidbox is using this PC's copy until it "
                            "comes back."), "Small", wrap=True)
            styled(warning, lambda widget: widget.setStyleSheet(f"color: {COLORS['yellow']};"))
            lines.append(warning)
        lines.append(row(button(i18n.t("Change folder"), host.choose_sync_folder, kind="secondary"),
                         button(i18n.t("Stop syncing"), host.stop_syncing, kind="secondary"), None))
        return card(*lines)

    def presets_card(self, current):
        saved = profiles.presets()
        lines = [label(i18n.t('Presets in {current}').format(current=current), "Section")]
        if not saved:
            lines.append(label(i18n.t("No presets yet. Open an instance's Settings and choose Save as a preset. They show "
                               "up when you create a new instance."), "Muted", wrap=True))
        for number, values in enumerate(saved):
            if number:
                lines.append(divider())
            example = instances.from_dict(values, id="preset", slot=0)
            words = column(label(values["name"], "Subheading"),
                           label(i18n.t('{android}  ·  {resolution}  ·  {cores} cores  ·  {value} GB  ·  {fps} FPS').format(
                                   android=i18n.t(example.android),
                                   resolution=i18n.t(example.resolution),
                                   cores=example.cores,
                                   value=example.ram // 1024,
                                   fps=example.fps), "Small"), spacing=2)
            lines.append(row(words, None, button(i18n.t("Delete"), lambda n=values["name"]: self.host.delete_preset(n),
                                                 kind="secondary")))
        return card(*lines)


class MacroEditor(Modal):
    """The steps of one macro, with the wait before each and a way to drop the ones you don't want"""

    def __init__(self, parent, controller, name):
        super().__init__(parent, i18n.t('Edit {name}').format(name=name),
                         i18n.t("Each step is a tap, swipe, hold, key press or smart step. Change how long it waits, or "
                         "remove it. Smart steps wait for the screen, or choose what to do by what is on it."),
                         width=700)
        self.controller = controller
        self.name = name
        self.add(row(button(i18n.t("Add a smart step at the start"), lambda: self.add_wait(-1), kind="secondary"), None))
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
        self.action(i18n.t("Done"))
        self.render()

    def macro(self):
        return json.loads(macros.file(self.name).read_text())

    def render(self):
        while self.rows.count():
            self.rows.takeAt(0).widget().deleteLater()
        found = macros.actions(self.macro())
        if not found:
            self.rows.addWidget(label(i18n.t("This macro has no steps left."), "Muted"))
        for number, action in enumerate(found):
            wait = QDoubleSpinBox()
            wait.setRange(0.0, 600.0)
            wait.setDecimals(2)
            wait.setSingleStep(0.1)
            wait.setSuffix(" s")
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
                    extra = [status, button(i18n.t("Check now"), lambda _=False, a=action, s=status: self.check(a, s),
                                            kind="secondary")]
                if action["step"].get("wait") not in ("end", "repeat"):
                    extra.append(button(i18n.t("Settings"), lambda _=False, n=number, a=action: self.settings(n, a),
                                        kind="secondary"))
            else:
                extra = [button(i18n.t("Add after"), lambda _=False, n=number: self.add_wait(n), kind="secondary")]
            self.rows.addWidget(row(step, label(action["label"], wrap=True), None, label(i18n.t("Waits"), "Small"), wait,
                                    *extra,
                                    button(i18n.t("Remove"), lambda _=False, n=number: self.remove(n), kind="secondary"),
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
            self.controller.notify.emit(i18n.t("Start Android to add or check wait steps"), "text")
            return None
        if list(self.display()) != [instance.width, instance.height]:
            self.controller.notify.emit(i18n.t("This macro was recorded on a different display size than this instance"),
                                        "bad")
            return None
        return bridge

    def settings(self, number, action):
        StepSettings(self.parent(), action["step"],
                     lambda changes: self.save(macros.update_step(self.macro(), number, **changes))).open()

    def add_wait(self, after):
        bridge = self.ready()
        if not bridge:
            return
        pixmap = QPixmap()
        try:
            pixmap.loadFromData(bridge.screenshot())
        except Exception:
            pixmap = QPixmap()
        if pixmap.isNull():
            self.controller.notify.emit(i18n.t("Couldn't read the screen"), "bad")
            return
        WaitStepDialog(self.parent(), bridge, self.display(), pixmap,
                       lambda steps, count: self.save(macros.add_steps(self.macro(), after, steps, count))).open()

    def check(self, action, status):
        bridge = self.ready()
        if not bridge:
            return
        if "picture" in action["step"]:
            localization.set_text(status, i18n.t("Found it") if macros.locate(bridge, self.display(), action["step"])
                           else i18n.t("Not on the screen right now"))
            return
        gap = macros.distance(bridge, self.display(), action["step"])
        if gap is None:
            localization.set_text(status, i18n.t("Can't read the screen"))
        elif gap <= action["step"].get("tolerance", 0.08):
            localization.set_text(status, i18n.t("Matches now"))
        else:
            localization.set_text(status, i18n.t("Doesn't match ({value:.0f}% different)").format(value=gap * 100))


class StepSettings(Modal):
    """Changes how strict a smart step is and how long it tries. What it looks at stays as it was marked"""

    def __init__(self, parent, step, on_save):
        super().__init__(parent, i18n.t("Step settings"), describe_for_settings(step), width=520)
        self.step = step
        self.on_save = on_save
        kind = step.get("wait")
        self.fields = {}
        if kind in macros.AREA_KINDS or kind == "find":
            self.fields["tolerance"] = choice([(i18n.t("{text} match").format(text=i18n.t(text)), value) for value, text in vision.TOLERANCES],
                                              self.closest(step.get("tolerance", 0.08)))
        if kind == "still":
            self.fields["hold"] = choice([(i18n.t('Still for {value:g} s').format(value=value), value) for value in macros.HOLDS],
                                         step.get("hold", 1.0))
        if kind in ("area", "still", "find"):
            self.fields["timeout"] = choice([(i18n.t(text), value) for value, text in macros.TIMEOUTS],
                                            step.get("timeout", 30))
        if kind == "until":
            self.fields["max"] = choice([(i18n.t('At most {value} times').format(value=value), value) for value in macros.REPEATS],
                                        step.get("max", 50))
        if kind != "if":
            self.fields["then"] = choice([(i18n.t("Stop the macro"), "stop"), (i18n.t("Carry on anyway"), "go")],
                                         step.get("then", "stop"))
        for name, widget in self.fields.items():
            self.add(widget)
        self.cancel()
        self.action(i18n.t("Save"), self.save)

    @staticmethod
    def closest(value):
        return min((tolerance for tolerance, _ in vision.TOLERANCES), key=lambda option: abs(option - value))

    def save(self):
        self.on_save({name: widget.currentData() for name, widget in self.fields.items()})
        return True


def describe_for_settings(step):
    return macros.describe_step(step) + i18n.t(". To look at something else, remove the step and add it again.")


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
    AREA_HINT = (i18n.t("Drag a box over something that only appears at the right moment, like a button or a title. "
                 "This is the screen as it is right now."))

    def __init__(self, parent, bridge, display, pixmap, on_add):
        super().__init__(parent, i18n.t("Add a smart step"), i18n.t("Make the macro wait for the game, or choose what to do by "
                         "what is on the screen."), width=700)
        self.bridge = bridge
        self.display = display
        self.on_add = on_add
        self.kind = choice([(i18n.t("Wait until the marked area looks the way it does now"), "area"),
                            (i18n.t("Wait until the screen stops changing (loading screens)"), "still"),
                            (i18n.t("If the marked area looks the way it does now, do the next steps"), "if"),
                            (i18n.t("Repeat the next steps until the marked area looks the way it does now"), "until"),
                            (i18n.t("Tap the marked picture wherever it shows up"), "find")], "area")
        self.kind.currentIndexChanged.connect(self.kind_changed)
        self.picker = AreaPicker(pixmap)
        self.hint = label(self.AREA_HINT, "Small", wrap=True)
        self.tolerance = choice([(i18n.t("{text} match").format(text=i18n.t(text)), value) for value, text in vision.TOLERANCES], 0.08)
        self.hold = choice([(i18n.t('Still for {value:g} s').format(value=value), value) for value in macros.HOLDS], 1.0)
        self.timeout = choice([(i18n.t(text), value) for value, text in macros.TIMEOUTS], 30)
        self.repeats = choice([(i18n.t('At most {value} times').format(value=value), value) for value in macros.REPEATS], 50)
        self.count = choice([(i18n.n("The next {count} step", "The next {count} steps", value), value) for value in range(1, 11)], 1)
        self.then = choice([(i18n.t("Stop the macro"), "stop"), (i18n.t("Carry on anyway"), "go")], "stop")
        self.give_up = label(i18n.t("Give up after"), "Small")
        self.covers = label(i18n.t("Covers"), "Small")
        self.add(self.kind)
        self.add(self.picker)
        self.add(self.hint)
        self.add(row(label(i18n.t("Match"), "Small"), self.tolerance, self.hold, self.covers, self.count, None, spacing=10))
        self.add(row(self.give_up, self.timeout, self.repeats, label(i18n.t("Then"), "Small"), self.then, None, spacing=10))
        self.cancel()
        self.action(i18n.t("Add step"), self.add_step)
        self.kind_changed()

    def kind_changed(self):
        kind = self.kind.currentData()
        area = kind in macros.AREA_KINDS or kind == "find"
        for widget in (self.picker, self.hint, self.tolerance):
            widget.setVisible(area)
        localization.set_text(self.hint, i18n.t("Drag a small box around a button or icon. The macro looks for it anywhere on the "
                          "screen and taps its middle.") if kind == "find" else self.AREA_HINT)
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
            localization.set_text(self.hint, i18n.t("Drag a box over the part of the screen to look at first."))
            return False
        region = vision.clean_region(region)
        if kind == "find":
            picture = macros.mark_picture(self.bridge, self.display, region)
            if picture is None:
                localization.set_text(self.hint, i18n.t("Couldn't read the screen. Try again."))
                return False
            if max(picture["w"], picture["h"]) > vision.MAX_PICTURE:
                localization.set_text(self.hint, i18n.t("That box is too big to search for. Drag a smaller one around just the button "
                                  "or icon."))
                return False
            if vision.flat(vision.decode(picture["pixels"])):
                localization.set_text(self.hint, i18n.t("That part of the screen is nearly one colour, so it would match almost "
                                  "anywhere. Include some of the icon's edge or its drawing."))
                return False
            self.on_add([macros.new_step("find", region, picture=picture, tolerance=self.tolerance.currentData(),
                                         timeout=timeout, then=then, display=self.display)], 1)
            return True
        seen = macros.look(self.bridge, self.display, {"wait": "area", "region": region})
        if seen is None:
            localization.set_text(self.hint, i18n.t("Couldn't read the screen. Try again."))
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


class LibraryPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.query = ""
        self.checking_list = False

    def refresh(self, controller):
        self.clear()
        host = self.host
        self.intro(i18n.t("Apps and games"), i18n.t(
                "What's installed on {name}. Open one, give a game its own frame rate, or put a shortcut to it "
                'on your desktop.').format(name=controller.instance.name))
        if not controller.on:
            self.add(card(label(i18n.t("Start Android to see what's installed."), "Muted"),
                          row(button(i18n.t("Start Android"), controller.start), None)))
            return
        if controller.apps is None:
            self.add(card(label(i18n.t("Looking at what's installed…"), "Muted")))
            def look():
                found = controller.emulator.apps()
                return found, controller.emulator.running_apps(found)

            host.run(look, lambda result: self.loaded(controller, *result), lambda _: None)
            return
        use_list = host.prefs["game_list"]
        if use_list:
            self.check_list(controller)
        refresh = button(i18n.t("Refresh"), lambda: self.reload(controller), kind="secondary")
        browse = button(i18n.t("Game list"), lambda: host.show_page("gamelist"), kind="secondary")
        browse.setVisible(use_list)
        search = QLineEdit(self.query)
        localization.set_text(search, i18n.t("Search apps"), 'setPlaceholderText')
        search.setClearButtonEnabled(True)
        search.setMinimumWidth(220)
        stop_all = button(i18n.p("instances toolbar", "Stop all"), lambda: host.stop_all_apps(controller), kind="secondary")
        stop_all.setVisible(bool(controller.running))
        install = button(i18n.t("Install APK…"), lambda: host.pick_apps(controller), kind="secondary")
        self.add(row(search, None, stop_all, browse, install, refresh))
        rows = []
        found = []
        # Running apps first, then by name
        for package in sorted(controller.apps, key=lambda p: (p not in controller.running, app_name(p).lower())):
            name = app_name(package)
            own = profiles.game(package).get("fps", 0)
            rates = [(i18n.t("Frame rate: same as instance"), 0), *[(f"{fps} FPS", fps) for fps in GAME_FRAME_RATES]]
            rate = choice(rates, own)
            rate.setMinimumWidth(210)
            rate.currentIndexChanged.connect(lambda _, p=package, box=rate: host.set_game_fps(controller, p,
                                                                                               box.currentData()))
            alive = package in controller.running
            setup = i18n.t("  ·  controls set up") if keymap.profile(package).exists() else ""
            listed = gamelist.entry(package) if use_list else None
            name = listed["name"] if listed else name
            lines = [label(name, "Subheading"), label(package + setup + (i18n.t("  ·  running") if alive else ""), "Small")]
            if listed:
                lines.append(self.list_line(controller, listed))
            words = column(*lines, spacing=2)
            from_list = [(i18n.t("Use the game list setup"), lambda p=package: host.use_game_setup(controller, p))] \
                if listed and (listed.get("fps") or listed.get("controls")) else []
            notes = [(i18n.t("Game list notes"), lambda found=listed: self.show_notes(found))] \
                if listed and listed.get("notes") else []
            more = menu_button([
                (i18n.t("Force stop"), lambda p=package: host.stop_app(controller, p)),
                (i18n.t("Create desktop shortcut"), lambda p=package: host.shortcut_for(controller, p)),
                (None, None),
                *from_list, *notes,
                *([(i18n.t("Share to the game list…"), lambda p=package, n=name: host.share_to_game_list(controller.instance.api, p, n)),
                   (None, None)] if use_list else []),
                (i18n.t("Clear data"), lambda p=package: host.clear_app_data(controller, p)),
                (i18n.t("Uninstall"), lambda p=package: host.uninstall_app(controller, p)),
            ])
            actions = [button(i18n.t("Stop"), lambda _=False, p=package: host.stop_app(controller, p), kind="secondary")] \
                if alive else []
            line = row(avatar(instances.initials(name), "raised"), words, None, rate, *actions,
                       button(i18n.t("Open"), lambda _=False, p=package: self.open_app(controller, p)), more, spacing=10)
            rows.append(line)
            found.append((f"{name} {package}".lower(), line))

        if rows:
            heading = label("", "Section")
            nothing = label(i18n.t("No apps match that search."), "Muted")

            def narrow(text):
                self.query = text
                words = text.lower().split()
                shown = 0
                for haystack, line in found:
                    match = all(word in haystack for word in words)
                    line.setVisible(match)
                    shown += match
                localization.set_text(heading, i18n.t('Installed · {value}').format(value=len(rows)) if shown == len(rows) else i18n.t('Installed · {shown} of {value}').format(shown=shown, value=len(rows)))
                nothing.setVisible(not shown)

            search.textChanged.connect(narrow)
            narrow(self.query)
            self.add(card(heading, nothing, *rows, spacing=12))
        else:
            self.add(card(label(i18n.t("Nothing installed yet. Get apps from Google Play, or drop an APK file on the screen."),
                                "Muted", wrap=True)))

    def list_line(self, controller, listed):
        line = label(i18n.t('Game list: {value}').format(value=gamelist.summary(listed, controller.instance.api)), "Small")
        tone = {"yes": "green", "partly": "yellow", "no": "red"}[listed["works"]]
        styled(line, lambda widget: widget.setStyleSheet(f"color: {COLORS[tone]};"))
        if listed.get("notes"):
            localization.set_text(line, listed["notes"], 'setToolTip')
        return line

    def show_notes(self, listed):
        modal = Modal(self.host.dialog_parent(), listed["name"], listed["notes"])
        modal.action(i18n.t("Close"))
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


LIST_FILTERS = ((i18n.t("Every game"), ""), (i18n.t("Works"), "yes"), (i18n.t("Partly works"), "partly"), (i18n.t("Doesn't work"), "no"),
                (i18n.t("Installed here"), "installed"), (i18n.t("Has a setup"), "setup"))


def when(seconds_ago):
    if seconds_ago < 90:
        return i18n.t("just now")
    if seconds_ago < 90 * 60:
        return i18n.t('{value} minutes ago').format(value=round(seconds_ago / 60))
    if seconds_ago < 36 * 60 * 60:
        return i18n.t('{value} hours ago').format(value=round(seconds_ago / 3600))
    return i18n.t('{value} days ago').format(value=round(seconds_ago / 86400))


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
        self.intro(i18n.t("Game list"), i18n.t("How well games run on Androidbox, from people who checked them. Use a game's setup "
                                "to start with its frame rate and controls, or add a game you've checked."))
        if not host.prefs["game_list"]:
            self.add(card(label(i18n.t("The game list is off, so Androidbox doesn't read it from GitHub."), "Muted",
                                wrap=True),
                          row(button(i18n.t("Turn it on"), lambda: (host.set_pref("game_list", True), self.fetch())), None)))
            return
        games = gamelist.games()
        checked = gamelist.checked()
        if self.fetching:
            status = i18n.t("Reading the list from GitHub…")
        elif checked:
            status = i18n.t('{value}  ·  updated {value2}').format(value=plural(len(games), 'game'), value2=when(time.time() - checked))
        else:
            status = i18n.t("Not read from GitHub yet.")
        fetch = button(i18n.t("Check now"), self.fetch, kind="secondary")
        fetch.setEnabled(not self.fetching)
        contribute = button(i18n.t("Add a game"), lambda: host.open_link(gamelist.CONTRIBUTE), kind="secondary")
        self.add(row(label(status, "Muted"), None, contribute, fetch))
        if not games:
            if not checked and not self.fetching:
                self.fetch()
            self.add(card(label(i18n.t("Nothing to show yet. The list downloads from GitHub the first time you open it, "
                                "and is kept for when you're offline."), "Muted", wrap=True)))
            return

        self.drafts()
        installed = set(controller.apps or []) if controller and controller.on else set()
        if controller and controller.on and controller.apps is None:
            host.run(controller.emulator.apps, lambda found: self.apps_loaded(controller, found), lambda _: None)
        search = QLineEdit(self.query)
        localization.set_text(search, i18n.t("Search games"), 'setPlaceholderText')
        search.setClearButtonEnabled(True)
        search.setMinimumWidth(220)
        only = choice(LIST_FILTERS, self.only)
        only.setMinimumWidth(180)
        self.add(row(search, only, None))

        heading = label("", "Section")
        nothing = label(i18n.t("No games match."), "Muted")
        rows = []
        for entry in sorted(games.values(), key=lambda found: found["name"].lower()):
            line = self.game_row(controller, entry, entry["package"] in installed)
            haystack = f"{entry['name']} {entry['package']}".lower()
            tags = {entry["works"]} | ({"installed"} if entry["package"] in installed else set()) | \
                ({"setup"} if entry.get("fps") or entry.get("controls") else set())
            rows.append((haystack, tags, line))

        def narrow(*_):
            self.query = search.text()
            self.only = only.currentData()
            words = self.query.lower().split()
            shown = 0
            for haystack, tags, line in rows:
                match = all(word in haystack for word in words) and (not self.only or self.only in tags)
                line.setVisible(match)
                shown += match
            localization.set_text(heading, i18n.t('Games · {value}').format(value=len(rows)) if shown == len(rows) else i18n.t('Games · {shown} of {value}').format(shown=shown, value=len(rows)))
            nothing.setVisible(not shown)

        search.textChanged.connect(narrow)
        only.currentIndexChanged.connect(narrow)
        narrow()
        self.add(card(heading, nothing, *[line for _, _, line in rows], spacing=14))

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
            seen = i18n.t('Played {value} on {value2}  ·  ').format(
                    value=gamelist.duration(record.get('seconds', 0)),
                    value2=gamelist.android_name(api)) \
                + (i18n.t("no crashes seen") if not crashes else i18n.n("{count} crash", "{count} crashes", crashes))
            words = column(label(name, "Subheading"), label(package, "Small"), label(seen, "Small"), spacing=2)
            dismiss = button(i18n.t("Dismiss"), lambda _=False, p=package, a=api: self.dismiss_draft(p, a), kind="secondary")
            draft = button(i18n.t("Draft it…"), lambda _=False, p=package, a=api, n=name, r=record:
                           self.host.share_to_game_list(a, p, n, r))
            line = row(avatar(instances.initials(name), "raised"), words, dismiss, draft, spacing=10)
            line.layout().setStretchFactor(words, 1)
            rows.append(line)
        self.add(card(label(i18n.t('Played here, not on the list · {value}').format(value=len(rows)), "Section"),
                      label(i18n.t("Androidbox drafts an entry from what it saw while you played. Check it before you "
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
                 label(package + (i18n.t("  ·  installed") if here else ""), "Small"), verdict]
        if entry.get("notes"):
            lines.append(label(entry["notes"], "Muted", wrap=True))
        words = column(*lines, spacing=2)
        actions = []
        if entry.get("fps") or entry.get("controls"):
            actions.append(button(i18n.t("Use setup"), lambda: host.use_game_setup(controller, package), kind="secondary"))
        if controller and controller.on and here:
            actions.append(button(i18n.t("Open"), lambda: (controller.launch(package), host.show_page("screen"))))
        elif controller and controller.on and installer.has_playstore(controller.instance.api) \
                and entry["works"] != "no":
            actions.append(button("Google Play", lambda: host.open_in_play(controller, package)))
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

        def failed(_):
            self.fetching = False
            self.host.toast(i18n.t("Couldn't read the game list from GitHub. The copy you have is kept"), "bad")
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
        self.title = label(i18n.t("Welcome to Androidbox"), "Heading")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text = label(i18n.t(
                'Androidbox downloads the official Android emulator and {IMAGE_NAME} with Google Play, straight '
                'from Google.').format(IMAGE_NAME=installer.IMAGE_NAME), "Muted", wrap=True)
        self.text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail = label(i18n.t("Checking download size…"), "Small")
        self.detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bar = Bar(8)
        self.bar.hide()
        self.action = button(i18n.t("Download and install"), self.install, size="large")
        self.action.setEnabled(False)
        self.legal = button(i18n.t("Android SDK License"), self.show_license, kind="link")
        self.legal.hide()
        self.mirrors = button(i18n.t("Slow or blocked? Use a mirror"), lambda: self.host.edit_mirrors(self.retry),
                              kind="link")
        for widget in (self.title, self.text, self.detail, self.bar):
            inner.addWidget(widget)
        inner.addSpacing(8)
        inner.addWidget(self.action)
        inner.addWidget(self.legal, alignment=Qt.AlignmentFlag.AlignHCenter)
        inner.addWidget(self.mirrors, alignment=Qt.AlignmentFlag.AlignHCenter)

    def begin(self, error=None):
        self.bar.hide()
        localization.set_text(self.action, i18n.t("Download and install"))
        self.action.setEnabled(False)
        localization.set_text(self.detail, error or i18n.t("Checking download size…"))
        styled(self.detail, lambda widget: widget.setStyleSheet(f"color: {COLORS['red']};" if error else ""))
        self.host.run(installer.resolve, self.ready, self.offline)

    def ready(self, result):
        self.packages, self.licenses = result
        missing = [package for package in self.packages if not package.installed]
        size = sum(package.size for package in missing) / 1e9
        if self.detail.styleSheet() == "":
            localization.set_text(self.detail, i18n.t('{size:.1f} GB, one-time download. By continuing you accept the license below.').format(
                    size=size))
        self.action.setEnabled(True)
        self.legal.show()

    def offline(self, error):
        localization.set_text(self.detail, i18n.t("Couldn't reach Google. Check your internet connection."))
        styled(self.detail, lambda widget: widget.setStyleSheet(f"color: {COLORS['red']};"))
        localization.set_text(self.action, i18n.t("Try again"))
        self.action.setEnabled(True)
        self.action.clicked.disconnect()
        self.action.clicked.connect(self.retry)

    def retry(self):
        self.action.clicked.disconnect()
        self.action.clicked.connect(self.install)
        self.begin()

    def show_license(self):
        show_text(self.host.dialog_parent(), i18n.t("Android SDK License"), "\n\n".join(self.licenses.values()))

    def install(self):
        missing = [package for package in self.packages if not package.installed]
        localization.set_text(self.title, i18n.t("Installing Android"))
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
        verb = {"download": i18n.t("Downloading"), "verify": i18n.t("Verifying"), "unpack": i18n.t("Unpacking")}[stage]
        amount = i18n.t("  ·  {done:,.0f} of {total:,.0f} MB").format(done=done / 1e6, total=total / 1e6) if stage == "download" else ""
        localization.set_text(self.text, f"{verb} {name}…")
        localization.set_text(self.detail, i18n.t('Step {value} of {count}{amount}').format(value=index + 1, count=count, amount=amount))
        self.bar.set_fraction(done / max(total, 1))

    def installed(self, _):
        self.host.setup_finished()

    def failed(self, error):
        localization.set_text(self.title, i18n.t("Welcome to Androidbox"))
        self.action.show()
        self.mirrors.show()
        self.begin(i18n.t('Setup stopped: {error}').format(error=error))


class NoAccelerationPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.setObjectName("Page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box = card(avatar(ICONS["info"], "yellow", 64, glyph=True),
                   label(i18n.t("Turn on virtualization"), "Heading"),
                   label(i18n.t("Android needs Windows Hypervisor Platform. Turn it on in Windows Features, restart your "
                         "PC, then open Androidbox again.") if native.WINDOWS else
                         i18n.t("Android needs KVM. Turn on virtualization (SVM or VT-x) in the BIOS, and make sure your "
                         "user can open /dev/kvm: add yourself to the kvm group, sign in again, then open "
                         "Androidbox again."), "Muted", wrap=True),
                   *([button(i18n.t("Open Windows Features"), lambda: subprocess.Popen(["OptionalFeatures.exe"]),
                             size="large")] if native.WINDOWS else []),
                   button(i18n.t("Check again"), host.check_acceleration, kind="secondary", size="large"))
        box.setFixedWidth(460)
        layout.addWidget(box)
