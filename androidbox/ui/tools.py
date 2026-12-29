from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QMenu, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from ..i18n import N_, _
from .controller import volume_text
from .theme import COLORS, ICONS
from .widgets import ToolButton, styled

ALWAYS_ON = {"fullscreen", "popout", "game", "more", "inspector"}
# The rest of the tools, in the More menu: label, host method, the state it shows (if it is a switch), and
# whether it needs a running Android
MORE = [
    (N_("Volume up"), "volume_up", None, True), (N_("Volume down"), "volume_down", None, True), None,
    (N_("Install apps…"), "choose_apps", None, False),
    (N_("Add files to Downloads…"), "choose_files", None, False),
    (N_("Save files from Android to your PC…"), "pull_files", None, True), None,
    (N_("Set location…"), "choose_location", None, True), (N_("Shake"), "shake", None, True), None,
    (N_("Eco mode: lower FPS and CPU use"), "toggle_eco", "eco", False),
    (N_("Sync input to every running instance"), "toggle_sync", "sync", False),
    (N_("Mute this instance: media and notifications"), "toggle_mute", "mute", True),
    (N_("Keep Androidbox on top of other windows"), "toggle_pin", "pin", False), None,
    (N_("Search everything…    Ctrl+K"), "open_palette", None, False),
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
            [("back", _("Back"), lambda: host.send_key("GoBack")),
             ("home", _("Home"), lambda: host.send_key("GoHome")),
             ("recents", _("Recent apps"), lambda: host.send_key("AppSwitch"))],
            [("rotate", _("Rotate  (Ctrl+Shift+O)"), host.rotate),
             ("fullscreen", _("Full screen  (F11)"), host.toggle_fullscreen),
             ("popout", _("Open in its own window  (Ctrl+Shift+W)"), host.toggle_popout, True)],
            [("game", _("Game controls on/off  (Ctrl+Shift+K)"), host.toggle_game_controls, True),
             ("keyboard", _("Edit game controls  (Ctrl+Shift+E)"), host.edit_controls, True),
             ("macro", _("Record a macro  (Ctrl+Shift+M)"), host.toggle_macro, True)],
            [("camera", _("Screenshot  (Ctrl+Shift+S)"), host.screenshot),
             ("record", _("Record the screen  (Ctrl+Shift+R)"), host.toggle_video, True)],
            [("info", _("Inspector: saved states, automation, network  (Ctrl+I)"), host.toggle_inspector, True),
             ("more", _("More tools"), self.show_more)],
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
        self.buttons["record"].setText(ICONS["stop"] if self.states["record"] else ICONS["record"])
        self.buttons["popout"].setToolTip(_("Put back in the main window  (Ctrl+Shift+W)") if self.host.popped
                                          else _("Open in its own window  (Ctrl+Shift+W)"))

    def more_menu(self):
        menu = QMenu(self)
        if self.volume:
            menu.addAction(self.volume, self.host.show_volume)
        for item in MORE:
            if item is None:
                menu.addSeparator()
                continue
            text, method, state, needs_live = item
            action = menu.addAction(_(text), getattr(self.host, method))
            action.setEnabled(self.live or not needs_live)
            if state:
                action.setCheckable(True)
                action.setChecked(self.states.get(state, False))
        return menu

    def show_more(self):
        menu = self.more_menu()
        button = self.buttons["more"]
        menu.exec(button.mapToGlobal(QPoint(-menu.sizeHint().width() - 4, button.height() - menu.sizeHint().height())))
