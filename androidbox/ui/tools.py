from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QMenu, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from .. import i18n
from . import localization
from .controller import volume_text
from .theme import COLORS, ICONS
from .widgets import ToolButton, styled

ALWAYS_ON = {"fullscreen", "popout", "game", "more", "inspector"}
# The rest of the tools, in the More menu: label, host method, the state it shows (if it is a switch), and
# whether it needs a running Android
MORE = [
    (i18n.t("Volume up"), "volume_up", None, True), (i18n.t("Volume down"), "volume_down", None, True), None,
    (i18n.t("Install apps…"), "choose_apps", None, False), (i18n.t("Add files to Downloads…"), "choose_files", None, False),
    (i18n.t("Save files from Android to your PC…"), "pull_files", None, True), None,
    (i18n.t("Set location…"), "choose_location", None, True), (i18n.t("Shake"), "shake", None, True), None,
    (i18n.t("Eco mode: lower FPS and CPU use"), "toggle_eco", "eco", False),
    (i18n.t("Sync input to every running instance"), "toggle_sync", "sync", False),
    (i18n.t("Mute this instance: media and notifications"), "toggle_mute", "mute", True),
    (i18n.t("Keep Androidbox on top of other windows"), "toggle_pin", "pin", False), None,
    (i18n.t("Search everything…    Ctrl+K"), "open_palette", None, False),
]


class ToolRail(QWidget):
    def __init__(self, host, horizontal=False):
        super().__init__()
        self.horizontal = horizontal
        self.setObjectName("Dock" if horizontal else "Tools")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.compact = False
        self.buttons = {}
        self.live = False
        self.states = {}
        self.volume = None
        groups = [
            [("back", i18n.t("Back"), lambda: host.send_key("GoBack")),
             ("home", i18n.t("Home"), lambda: host.send_key("GoHome")),
             ("recents", i18n.t("Recent apps"), lambda: host.send_key("AppSwitch"))],
            [("rotate", i18n.t("Rotate  (Ctrl+Shift+O)"), host.rotate),
             ("fullscreen", i18n.t("Full screen  (F11)"), host.toggle_fullscreen),
             ("popout", i18n.t("Open in its own window  (Ctrl+Shift+W)"), host.toggle_popout, True)],
            [("game", i18n.t("Game controls on/off  (Ctrl+Shift+K)"), host.toggle_game_controls, True),
             ("keyboard", i18n.t("Edit game controls  (Ctrl+Shift+E)"), host.edit_controls, True),
             ("macro", i18n.t("Record a macro  (Ctrl+Shift+M)"), host.toggle_macro, True)],
            [("camera", i18n.t("Screenshot  (Ctrl+Shift+S)"), host.screenshot),
             ("record", i18n.t("Record the screen  (Ctrl+Shift+R)"), host.toggle_video, True)],
            [("info", i18n.t("Inspector: saved states, automation, network  (Ctrl+I)"), host.toggle_inspector, True),
             ("more", i18n.t("More tools"), self.show_more)],
        ]
        column = QWidget()
        layout = QHBoxLayout(column) if horizontal else QVBoxLayout(column)
        layout.setContentsMargins(8, 10, 8, 10)
        layout.setSpacing(2 if horizontal else 4)
        middle = Qt.AlignmentFlag.AlignVCenter if horizontal else Qt.AlignmentFlag.AlignHCenter
        for number, group in enumerate(groups):
            if number:
                line = QFrame()
                line.setFixedSize(*((1, 22) if horizontal else (24, 1)))
                styled(line, lambda widget: widget.setStyleSheet(f"background: {COLORS['line']};"))
                layout.addWidget(line, alignment=middle)
            for name, tooltip, action, *checkable in group:
                tool = ToolButton(ICONS[name], tooltip, action, checkable=bool(checkable))
                self.buttons[name] = tool
                layout.addWidget(tool, alignment=middle)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        if horizontal:
            outer.addWidget(column)
            self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        else:
            layout.addStretch(1)
            scroll = QScrollArea()
            scroll.setWidget(column)
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            outer.addWidget(scroll)
        self.host = host
        self.layout_margins = layout
        self.apply_compact(False)

    def apply_compact(self, compact):
        self.compact = compact
        margin = 4 if compact else 8
        if self.horizontal:
            self.setFixedHeight(44 if compact else 54)
            self.layout_margins.setContentsMargins(10, margin - 2, 10, margin - 2)
        else:
            self.setFixedWidth(40 if compact else 56)
            self.layout_margins.setContentsMargins(margin, 10, margin, 10)
        for tool in self.buttons.values():
            tool.set_compact(compact)

    def refresh(self, controller, prefs, editing):
        if prefs["compact_tools"] != self.compact:
            self.apply_compact(prefs["compact_tools"])
        self.live = controller is not None and controller.on
        for name, tool in self.buttons.items():
            tool.setEnabled(self.live or name in ALWAYS_ON)
        self.states = {
            "popout": self.host.popped,
            "game": prefs["game_controls"],
            "keyboard": editing,
            "macro": bool(controller and controller.recording_macro),
            "record": bool(controller and controller.recording_video),
            "eco": bool(controller and controller.instance.eco),
            "sync": prefs["sync_input"],
            "mute": bool(controller and controller.instance.muted),
            "pin": prefs["always_on_top"],
            "info": prefs["inspector"],
        }
        self.volume = volume_text(controller.volume) if self.live and controller.volume else None
        for name, checked in self.states.items():
            if name in self.buttons:
                self.buttons[name].setChecked(checked)
        localization.set_text(self.buttons["record"], ICONS["stop"] if self.states["record"] else ICONS["record"])
        localization.set_text(self.buttons["popout"], i18n.t("Put back in the main window  (Ctrl+Shift+W)") if self.host.popped
                                          else i18n.t("Open in its own window  (Ctrl+Shift+W)"), 'setToolTip')

    def more_menu(self):
        menu = QMenu(self)
        if self.volume:
            localization.add_action(menu, self.volume, self.host.show_volume)
        for item in MORE:
            if item is None:
                menu.addSeparator()
                continue
            text, method, state, needs_live = item
            action = localization.add_action(menu, text, getattr(self.host, method))
            action.setEnabled(self.live or not needs_live)
            if state:
                action.setCheckable(True)
                action.setChecked(self.states.get(state, False))
        return menu

    def show_more(self):
        menu = self.more_menu()
        button = self.buttons["more"]
        menu.exec(button.mapToGlobal(QPoint(-menu.sizeHint().width() - 4, button.height() - menu.sizeHint().height())))
