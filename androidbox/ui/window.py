import json
import random
import re
import os
import shutil
import threading
import time
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QPoint, QRect, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLineEdit, QMainWindow,
                               QMenu, QPlainTextEdit, QScrollArea, QStackedWidget, QSystemTrayIcon, QVBoxLayout,
                               QWidget)

from .. import (VERSION, browser, claude, diagnostics, emulator, gamelist, i18n, installer, instances, keymap, macros,
                mirror, native, paths, profiles, relocate, settings, system, updates)
from ..hotkeys import DECLINED, UNSUPPORTED, Hotkeys
from ..i18n import N_, _, ngettext
from . import tasks
from .controller import Controller
from .host import ScreenActions
from .pages import (ControlsPage, GameListPage, InstancesPage, LibraryPage, MacrosPage, NoAccelerationPage, ProfilePage, Progress,
                    ScreenPage, SettingsPage, SetupPage, app_name, show_text)
from . import fun
from .palette import Palette
from .phone import PhoneView
from .popout import PopoutWindow
from .remote import RemotePlay, show_link
from . import theme
from .theme import COLORS, ICONS, Fonts, stylesheet
from .widgets import (STATE_WORDS, STATUS_COLORS, InstanceButton, Modal, NavButton, ProfileButton, TabButton, Toast,
                      Offer, ToolButton, button, column, confirm, divider, glyph_css, label, retheme, row, style_title_bar,
                      WrapLayout, fit_placeholder, wrap_button_text)

# The width the sidebar leaves its buttons
SIDEBAR_ROOM = 236

PAGES = {
    "screen": ("screen", N_("Screen")),
    "controls": ("game", N_("Game controls")),
    "macros": ("macro", N_("Macros")),
    "library": ("library", N_("Apps")),
    "settings": ("settings", N_("Settings")),
    "instances": ("apps", N_("All instances")),
    "profile": ("person", N_("Profile")),
    "gamelist": ("game", N_("Game list")),
}

GLOBAL_PAGES = ("instances", "profile", "gamelist")
# The header detail (a package name, say) is cut down to fit, but never below this or past the longer one
HEADER_DETAIL_WIDTHS = (120, 240)

UPDATE_CHECK_HOURS = 6


def update_permission():
    if native.WINDOWS:
        return _("Windows may ask for permission first.")
    install = system.linux_install()
    # Installed under /usr, the update runs as root through pkexec
    return _("Your password is asked for first, because it's installed for every user.") \
        if install and install[0] == "system" else ""


STATES = {"on": N_("Running"), "booting": N_("Starting…"), "stopping": N_("Shutting down…"),
          "crashed": N_("Stopped unexpectedly")}
BACKUP_FILTER = N_("Androidbox backup (*.androidbox)")
LAYOUT_FILTER = N_("Game controls (*.json)")
PROFILE_FILTER = N_("Androidbox profile (*{ext})")


class MainWindow(QMainWindow, ScreenActions):
    def __init__(self, background=False, request=None):
        super().__init__()
        self.setWindowTitle("Androidbox")
        self.setWindowIcon(QIcon(str(paths.ICON)))
        self.resize(1280, 840)
        self.setMinimumSize(980, 660)
        profiles.start()
        self.prefs = settings.load()
        if self.prefs["window_geometry"]:
            # Qt moves a window saved on a monitor that is gone back onto one that is there
            self.restoreGeometry(QByteArray.fromBase64(self.prefs["window_geometry"].encode()))
        installer.set_mirrors(self.prefs["mirrors"])
        if self.prefs["claude_access"]:
            claude.enable()
        self.instances = instances.load()
        self.controllers = {}
        self.remote = RemotePlay(self)
        self.instance_buttons = {}
        self.popouts = {}
        self.deleting = set()
        self.current = None
        self.page = "instances"
        self.closing = False
        self.was_maximized = False
        self.background = background
        self.startup_request = request if request and (request["instance"] or request["launch"]) else None
        self.boss_hidden = False
        self.hidden_popouts = []
        self.told_about_tray = False
        self.logo_taps = []
        self.konami = 0
        self.pending_update = None
        self.offered_update = None
        self.update_timer = QTimer(self, interval=UPDATE_CHECK_HOURS * 3600 * 1000, timeout=self.check_for_updates)
        self.hotkeys = Hotkeys(QApplication.instance())
        self.hotkeys.refused.connect(self.hotkeys_answered)
        self.announce_hotkeys = False
        self.konami_listening = False
        self.listen_for_konami(True)
        tasks.relay.on_error = self.report

        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.build_sidebar())
        main = QWidget()
        main.setObjectName("Main")
        main.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        main_layout.addWidget(self.build_header())
        self.stack = QStackedWidget()
        main_layout.addWidget(self.stack, 1)
        root.addWidget(main, 1)
        self.toaster = Toast(central)
        self.offer = Offer(central)
        # The game in front of each instance and since when, while drafting game list entries is on
        self.sessions = {}
        self.fault = None
        self.fault_parts = (central, main)
        self.stack.currentChanged.connect(lambda _: self.fault and self.fault.update())
        self.sync_fault()

        self.screen = ScreenPage(self)
        self.pages = {
            "screen": self.screen,
            "controls": ControlsPage(self),
            "macros": MacrosPage(self),
            "library": LibraryPage(self),
            "settings": SettingsPage(self),
            "instances": InstancesPage(self),
            "profile": ProfilePage(self),
            "gamelist": GameListPage(self),
        }
        self.setup = SetupPage(self)
        self.no_acceleration = NoAccelerationPage(self)
        for page in (*self.pages.values(), self.setup, self.no_acceleration):
            self.stack.addWidget(page)
        self.install_shortcuts()
        self.profile_timer = QTimer(self, interval=3000, timeout=self.watch_profile)
        self.profile_timer.start()
        self.scheduled = {}
        self.schedule_timer = QTimer(self, interval=20_000, timeout=self.run_schedule)
        self.schedule_timer.start()
        self.live_timer = QTimer(self, interval=3000, timeout=self.update_live)
        self.live_timer.start()
        self.tray = None
        self.setup_tray()
        self.update_hotkeys()
        self.apply_always_on_top()
        self.run(relocate.clean_up_old_location, failed=lambda _: None)

        if installer.is_installed():
            self.open_instances()
        else:
            self.show_onboarding(self.setup)
            self.setup.begin()

    def sync_fault(self):
        """The Glitch theme's scanline overlay exists only while that theme is on."""
        if theme.glitched() and self.fault is None:
            self.add_fault(*self.fault_parts)
        elif not theme.glitched() and self.fault is not None:
            self.fault.hide()
            self.fault.deleteLater()
            self.fault = None

    def add_fault(self, central, main):
        from .glitch import Fault

        def inside(widget):
            return QRect(widget.mapTo(central, QPoint(0, 0)), widget.size())

        def regions():
            # Scanlines go on the chrome and the pages, never over the Android screen itself
            areas = [inside(self.sidebar), inside(self.header)]
            if self.stack.currentWidget() is not self.screen:
                areas.append(inside(self.stack))
            return areas

        self.fault = Fault(central, regions)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "header_stats"):
            self.fit_header()

    def showEvent(self, event):
        style_title_bar(self)

    def build_sidebar(self):
        self.sidebar = QWidget()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.sidebar.setFixedWidth(SIDEBAR_ROOM + 28)
        layout = QVBoxLayout(self.sidebar)
        layout.setContentsMargins(14, 0, 14, 14)
        layout.setSpacing(6)

        logo = label()
        logo.setPixmap(QIcon(str(paths.ICON)).pixmap(26, 26))
        brand = row(logo, label("Androidbox", "Brand"), None, spacing=10, margins=(4, 0, 0, 0))
        brand.setFixedHeight(68)
        brand.mousePressEvent = lambda event: self.logo_clicked()
        layout.addWidget(brand)

        add = ToolButton(ICONS["add"], _("Create an instance"), self.new_instance)
        add.setFixedSize(28, 28)
        layout.addWidget(row(label(_("Instances"), "Section"), None, add, margins=(4, 4, 0, 2)))
        self.instance_list = QVBoxLayout()
        self.instance_list.setContentsMargins(0, 0, 0, 0)
        self.instance_list.setSpacing(6)
        list_holder = QWidget()
        list_holder.setLayout(self.instance_list)
        self.instance_scroll = QScrollArea()
        self.instance_scroll.setWidget(list_holder)
        self.instance_scroll.setWidgetResizable(True)
        self.instance_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.instance_scroll)
        self.overview = NavButton(ICONS["apps"], _("All instances"))
        self.overview.clicked.connect(lambda: self.select(None))
        layout.addWidget(self.overview)
        self.game_list_nav = NavButton(ICONS["game"], _("Game list"))
        self.game_list_nav.clicked.connect(lambda: self.show_page("gamelist"))
        self.game_list_nav.setVisible(self.prefs["game_list"])
        layout.addWidget(self.game_list_nav)
        layout.addStretch(1)

        self.search_button = button("", self.open_palette, kind="secondary")
        self.search_button.ensurePolished()
        wrap_button_text(self.search_button, _("Search everything  ·  Ctrl+K"), SIDEBAR_ROOM)
        layout.addWidget(self.search_button)
        self.status = label("", "Small")
        self.status.setContentsMargins(4, 6, 0, 4)
        self.power = button(_("Start Android"), self.toggle_power)
        self.power_area = column(self.status, self.power, spacing=0)
        layout.addWidget(self.power_area)
        work = button(_("Find my work"), lambda: QDesktopServices.openUrl(QUrl("https://wolklaw.dev")), kind="quiet")
        work.setToolTip(_("Opens wolklaw.dev"))
        thank = button(_("Thank the dev"), lambda: QDesktopServices.openUrl(QUrl("https://paypal.me/Wolklaw")),
                       kind="quiet")
        thank.setToolTip(_("Opens PayPal"))
        layout.addWidget(row(None, work, thank, None, margins=(0, 4, 0, 0)))
        return self.sidebar

    def build_header(self):
        self.header = QFrame()
        self.header.setObjectName("Header")
        self.header_text = ("", "")
        # The header's width, not the window's, decides what fits in it
        self.header.installEventFilter(self)
        self.header.setFixedHeight(68)
        # The tabs go on a line of their own when their names don't fit beside the title
        lines = QVBoxLayout(self.header)
        lines.setContentsMargins(0, 0, 0, 0)
        lines.setSpacing(0)
        top = QWidget()
        top.setFixedHeight(68)
        lines.addWidget(top)
        layout = self.header_line = QHBoxLayout(top)
        layout.setContentsMargins(28, 0, 24, 0)
        layout.setSpacing(24)
        self.header_title = label("", "HeaderTitle")
        self.header_detail = label("", "Small")
        layout.addWidget(column(self.header_title, self.header_detail, spacing=0))
        # The pages of an instance are tabs up here, so the sidebar is only about which instance
        self.tabs = QWidget()
        tabs_layout = WrapLayout(self.tabs)
        tabs_layout.setContentsMargins(0, 0, 0, 0)
        tabs_layout.setSpacing(6)
        self.nav_buttons = {}
        for name in ("screen", "controls", "macros", "library", "settings"):
            tab = TabButton(_(PAGES[name][1]))
            tab.clicked.connect(lambda _=False, page=name: self.show_page(page))
            self.nav_buttons[name] = tab
            tabs_layout.addWidget(tab)
        self.page_section = self.tabs
        layout.addWidget(self.tabs)
        layout.addStretch(1)
        self.header_stats = label("", "Chip")
        self.header_stats.hide()
        layout.addWidget(self.header_stats, 0, Qt.AlignmentFlag.AlignVCenter)
        self.profile_chip = ProfileButton()
        self.profile_chip.setToolTip(_("Your profile: game controls, macros, presets and preferences"))
        self.profile_chip.clicked.connect(self.open_profile_menu)
        self.show_profile_name()
        layout.addWidget(self.profile_chip)
        return self.header

    def run(self, work, then=None, failed=None):
        tasks.background(work, then, failed)

    def later(self, callback):
        tasks.on_main_thread(callback)

    def toast(self, text, tone="text"):
        self.toaster.show_message(text, tone)

    def dialog_parent(self):
        return self.centralWidget()

    def report(self, details):
        paths.DATA.mkdir(parents=True, exist_ok=True)
        paths.CRASH_LOG.write_text(details)
        modal = Modal(self.dialog_parent(), _("Something went wrong"), details.strip().splitlines()[-1])
        modal.action(_("OK"))
        modal.open()

    def active(self):
        return self.controllers.get(self.current)

    def show_onboarding(self, page):
        self.sidebar.hide()
        self.header.hide()
        self.stack.setCurrentWidget(page)

    def open_instances(self):
        self.sidebar.show()
        self.header.show()
        if not self.instances:
            cores, ram = system.suggested_hardware()
            instances.create(self.instances, "Main", cores=cores, ram=ram)
        for instance in self.instances:
            self.add_controller(instance)
        selected = self.prefs["selected"]
        self.select(selected if selected in self.controllers else self.instances[0].id)
        self.check_acceleration()
        self.check_for_updates()
        self.update_timer.start()
        if self.prefs["seen_version"] and self.prefs["seen_version"] != VERSION and not paths.MIGRATED:
            self.toast(_("Androidbox updated to {version}. What's new is on the GitHub releases page").format(
                version=VERSION), "good")
        if self.prefs["seen_version"] != VERSION:
            self.set_pref("seen_version", VERSION)
        if paths.MIGRATED:
            self.toast(_("Welcome back to Androidbox. Your instances and settings were moved over from DroidCore"),
                       "good")
        if profiles.sync_missing():
            self.toast(_("Your sync folder isn't available. Using this PC's copy of your profiles for now"), "bad")
        for controller in self.controllers.values():
            if controller.instance.autostart:
                controller.start()
        if self.startup_request:
            request, self.startup_request = self.startup_request, None
            self.handle_request(request)

    def setup_finished(self):
        self.open_instances()
        if self.active():
            self.active().start()

    def check_acceleration(self):
        def checked(result):
            ok, reason = result
            if not ok:
                self.show_onboarding(self.no_acceleration)
            elif self.stack.currentWidget() is self.no_acceleration:
                self.sidebar.show()
                self.header.show()
                self.select(self.current)

        self.run(emulator.hardware_acceleration, checked)

    def add_controller(self, instance):
        controller = Controller(instance, self.instances)
        self.controllers[instance.id] = controller
        controller.changed.connect(lambda: self.controller_changed(controller))
        controller.app_changed.connect(lambda: self.app_changed(controller))
        controller.macros_changed.connect(lambda: self.macros_changed(controller))
        controller.image_missing.connect(lambda: self.get_image(controller))
        controller.notify.connect(self.toast)
        controller.android_notification.connect(lambda found: self.show_android_notification(controller, found))
        item = InstanceButton(instance)
        item.clicked.connect(lambda: self.select(instance.id))
        item.power_clicked.connect(lambda: self.toggle_controller(controller))
        item.menu_requested.connect(lambda where: self.instance_menu(controller, where))
        self.instance_buttons[instance.id] = item
        self.instance_list.addWidget(item)
        self.fit_instance_list()
        return controller

    def instance_menu(self, controller, where):
        """Right-click on an instance in the sidebar: the things people do to one without opening it first"""
        instance = controller.instance
        busy = controller.state in ("booting", "stopping")
        off = controller.state in ("off", "crashed")
        menu = QMenu(self)

        def opened(page):
            self.select(instance.id)
            self.show_page(page)

        menu.addAction(_("Start") if off else _("Stop"),
                       lambda: self.toggle_controller(controller)).setEnabled(not busy)
        menu.addAction(_("Open in its own window"), lambda: self.pop_out(controller))
        menu.addAction(_("Settings"), lambda: opened("settings"))
        if not instance.real:
            menu.addAction(_("Clone"), lambda: self.clone_instance(controller)).setEnabled(off)
            menu.addAction(_("Back up…"), lambda: self.back_up(controller)).setEnabled(off)
        menu.addSeparator()
        menu.addAction(_("Remove") if instance.real else _("Delete…"), lambda: self.delete_instance(controller))
        menu.exec(where)

    def remove_controller(self, controller):
        controller.timer.stop()
        controller.detach()
        del self.controllers[controller.instance.id]
        self.instance_buttons.pop(controller.instance.id).deleteLater()
        self.fit_instance_list()

    def fit_instance_list(self):
        rows = min(len(self.instance_buttons), 5)
        self.instance_scroll.setFixedHeight(rows * 72 + max(rows - 1, 0) * 6)

    def select(self, instance_id):
        if instance_id not in self.controllers:
            instance_id = None
        if instance_id != self.current:
            target = self.controllers.get(instance_id)
            self.screen.phone.show_controller(None if instance_id in self.popouts else target)
        self.current = instance_id
        self.prefs["selected"] = instance_id
        settings.save(self.prefs, "selected")
        self.overview.setChecked(instance_id is None)
        for key, item in self.instance_buttons.items():
            item.setChecked(key == instance_id)
        self.page_section.setVisible(instance_id is not None)
        self.power_area.setVisible(instance_id is not None)
        self.update_power()
        self.show_page("screen" if instance_id else "instances")
        self.update_mirrors()

    def update_power(self):
        controller = self.active()
        if not controller:
            return
        state = controller.state
        color = STATUS_COLORS.get(state, COLORS["dim"])
        self.status.setText(f"<span style='color:{color}'>●</span>&nbsp; {_(STATES.get(state, N_('Off')))} · "
                            f"{controller.instance.android}")
        off = state in ("off", "crashed")
        wrap_button_text(self.power, _("Start Android") if off else _("Stop Android"), SIDEBAR_ROOM)
        # One green button per view: the Screen page already has its own Start Android in the middle
        self.power.setProperty("kind", None if off and self.page != "screen" else "secondary")
        self.power.setEnabled(state != "stopping")
        self.power.style().unpolish(self.power)
        self.power.style().polish(self.power)

    def show_page(self, name):
        controller = self.active()
        if not controller and name not in GLOBAL_PAGES:
            name = "instances"
        if self.screen.phone.editing and name != "screen":
            self.screen.phone.finish_editing()
        self.page = name
        self.listen_for_konami(name == "instances")
        page = self.pages[name]
        if name == "library":
            page.visit(controller)
        elif name in GLOBAL_PAGES:
            page.refresh()
        elif name == "screen":
            page.refresh(controller, controller.instance.id in self.popouts)
        else:
            page.refresh(controller)
        self.stack.setCurrentWidget(page)
        for key, nav in self.nav_buttons.items():
            nav.setChecked(key == name)
        self.overview.setChecked(self.current is None and name == "instances")
        self.game_list_nav.setChecked(name == "gamelist")
        # An instance's tabs belong to the instance's own pages, not to All instances or Profile
        self.page_section.setVisible(controller is not None and name not in GLOBAL_PAGES)
        self.update_power()
        self.update_header()

    def show_screen(self):
        if self.page != "screen":
            self.show_page("screen")

    def update_header(self):
        controller = self.active()
        if self.page in GLOBAL_PAGES or not controller:
            title = _(PAGES[self.page][1])
            running = sum(1 for c in self.controllers.values() if c.state == "on")
            detail = _("{running} of {total} running").format(running=running, total=len(self.controllers)) \
                if self.page == "instances" else ""
        else:
            title = controller.instance.name
            detail = controller.package if self.page == "screen" and controller.on and controller.package else \
                f"{controller.instance.android}  ·  {_(STATE_WORDS.get(controller.state, N_('Off')))}"
        self.header_text = (title, detail)
        self.header_title.setToolTip(title)
        self.header_detail.setToolTip(detail)
        self.update_stats()

    def update_stats(self):
        controller = self.active()
        usage = controller.usage if controller and controller.on else None
        if usage:
            self.header_stats.setText(_("{cpu:.0f}% CPU  ·  {ram:.1f} GB").format(cpu=usage[0], ram=usage[1]))
        self.header_stats.setProperty("wanted", bool(usage))
        self.fit_header()

    def fit_header(self):
        """Gives the title, the detail and the CPU chip only the room the tabs and the profile leave them. A long
        package name, a long instance name or a wider font (Linux has no Segoe UI) must never squeeze the tabs."""
        layout = self.header_line
        gap = layout.spacing()
        margins = layout.contentsMargins()
        room = self.header.width() - margins.left() - margins.right() - gap
        shortest, longest = HEADER_DETAIL_WIDTHS
        if not self.tabs.isHidden():
            tabs = self.nav_buttons.values()
            # What is left beside the title and the profile, with the gaps either side of the tabs
            words = max(self.header_title.fontMetrics().horizontalAdvance(self.header_text[0]),
                        min(self.header_detail.fontMetrics().horizontalAdvance(self.header_text[1]), longest))
            spare = room - self.profile_chip.full_width() - max(words, shortest) - 2 * gap
            for tab in tabs:
                tab.set_tight(False)
            needed = self.tabs.sizeHint().width() + gap
            for tab in tabs:
                tab.set_tight(spare < needed)
            self.tabs.layout().invalidate()
            needed = self.tabs.sizeHint().width()
            below = needed > spare
            self.place_tabs(below)
            if not below:
                room -= needed + gap
        else:
            self.place_tabs(False)
        # In a narrow window the profile shows just its badge; its name is in the menu it opens
        self.profile_chip.set_compact(room - self.profile_chip.full_width() < shortest)
        room -= self.profile_chip.width()
        title, detail = self.header_text
        detail_width = self.header_detail.fontMetrics().horizontalAdvance(detail)
        title_width = self.header_title.fontMetrics().horizontalAdvance(title)
        wanted = max(title_width, min(detail_width, longest))
        chip = self.header_stats.sizeHint().width() + gap
        # The sidebar card already shows the CPU and memory, so the header chip is the first thing to go
        stats = bool(self.header_stats.property("wanted")) and room - chip >= wanted
        self.header_stats.setVisible(stats)
        if stats:
            room -= chip
        room = max(room, shortest)
        self.header_title.setText(self.header_title.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, room))
        self.header_detail.setText(self.header_detail.fontMetrics().elidedText(
            detail, Qt.TextElideMode.ElideMiddle, min(room, longest)))

    def place_tabs(self, below):
        """Puts the tabs beside the title, or on a second line under it, and sizes the header to match."""
        lines = self.header.layout()
        height = 68
        # Moving to another layout hides a widget until later, which must not read as "this page has no tabs"
        hidden = self.tabs.isHidden()
        if below:
            if lines.indexOf(self.tabs) < 0:
                self.header_line.removeWidget(self.tabs)
                lines.addWidget(self.tabs)
            self.tabs.setMinimumWidth(0)
            self.tabs.layout().setContentsMargins(22, 0, 18, 8)
            self.tabs.setFixedHeight(self.tabs.layout().heightForWidth(self.header.width()))
            height += self.tabs.height()
        else:
            if lines.indexOf(self.tabs) >= 0:
                lines.removeWidget(self.tabs)
                self.header_line.insertWidget(1, self.tabs)
            self.tabs.layout().setContentsMargins(0, 0, 0, 0)
            self.tabs.setMinimumHeight(0)
            self.tabs.setMaximumHeight(16777215)
            # One line of tabs: they only wrap once they are under the title and wider than the window
            self.tabs.setMinimumWidth(self.tabs.layout().sizeHint().width())
        self.tabs.setVisible(not hidden)
        self.header.setFixedHeight(height)

    def controller_changed(self, controller):
        if controller.state != "on":
            self.track_play(controller)
        item = self.instance_buttons.get(controller.instance.id)
        if item:
            item.set_state(controller.state)
        popout = self.popouts.get(controller.instance.id)
        if popout:
            popout.refresh()
        if self.page == "instances":
            self.pages["instances"].catch_up()
            self.update_header()
        if controller is self.active():
            self.update_power()
            self.update_header()
            if self.page == "library":
                self.pages["library"].catch_up(controller)
            elif self.page in ("screen", "settings", "macros", "controls"):
                self.show_page(self.page)
        self.update_live()
        self.update_mirrors()

    def app_changed(self, controller):
        self.track_play(controller)
        self.offer_game_setup(controller)
        if controller is self.active():
            self.update_header()
            if self.page == "controls":
                self.pages["controls"].refresh(controller)
            elif self.page == "screen":
                # The side panel's "Keep <game> running" names the game in front, so it follows the game
                self.refresh_tools()
        popout = self.popouts.get(controller.instance.id)
        if popout:
            popout.refresh_tools()

    def macros_changed(self, controller):
        active = self.active()
        if controller is active:
            if self.page == "macros":
                self.pages["macros"].refresh(controller)
            self.refresh_tools()
        elif active and self.page == "macros" and active.instance.group and controller in self.in_group(
                active.instance.group):
            # The page shows whether a macro is still playing anywhere in the group
            self.pages["macros"].refresh(active)
        popout = self.popouts.get(controller.instance.id)
        if popout:
            popout.refresh_tools()

    def controls_changed(self):
        if self.page == "controls" and self.active():
            self.pages["controls"].refresh(self.active())
        self.screen.phone.update()
        for popout in self.popouts.values():
            popout.screen.phone.update()

    def set_pref(self, key, value):
        self.prefs[key] = value
        settings.save(self.prefs, key)
        if key == "mirrors":
            installer.set_mirrors(value)
        if key == "claude_access":
            claude.enable() if value else claude.disable()
        if key == "game_list":
            self.game_list_nav.setVisible(value)
        if key in ("game_list", "game_list_drafts"):
            for controller in self.controllers.values():
                self.track_play(controller)
        if key == "sync_input":
            self.update_mirrors()
        if key == "close_to_tray":
            self.update_tray()
        if key in ("remote_play", "remote_port"):
            self.remote.apply()
        if key == "always_on_top":
            self.apply_always_on_top()
        self.refresh_tools()
        self.screen.phone.update()
        for popout in self.popouts.values():
            popout.refresh_tools()
            popout.screen.phone.update()

    def set_theme(self, name, box=None):
        if name == self.prefs["theme"] or self.closing:
            return
        self.set_pref("theme", name)
        # Later, so the Settings page isn't rebuilt from inside the drop-down that asked for this
        QTimer.singleShot(0, self.apply_theme)

    def apply_theme(self):
        """Switch every window to the saved theme without restarting. Running instances are not touched."""
        if self.closing:
            return
        theme.use(self.prefs["theme"])
        Fonts.load()
        QApplication.instance().setStyleSheet(stylesheet())
        retheme()
        self.sync_fault()
        for window in (self, *self.popouts.values()):
            style_title_bar(window)
        # Pages and the sidebar card write colours into their text when they refresh, so refresh the one showing
        if self.stack.currentWidget() in self.pages.values():
            self.show_page(self.page)
        else:
            self.update_power()
        for controller in self.controllers.values():
            item = self.instance_buttons.get(controller.instance.id)
            if item:
                item.set_state(controller.state)
        self.screen.phone.update()
        for popout in self.popouts.values():
            popout.screen.phone.update()

    def update_mirrors(self):
        active = self.active()
        for controller in self.controllers.values():
            if controller.bridge:
                controller.bridge.mirrors = []
        if active and active.bridge and self.prefs["sync_input"]:
            active.bridge.mirrors = [c.bridge for c in self.controllers.values() if c is not active and c.bridge]

    def toggle_power(self):
        controller = self.active()
        if controller:
            self.toggle_controller(controller)

    def pop_out(self, controller):
        key = controller.instance.id
        if key in self.popouts:
            self.popouts[key].raise_()
            self.popouts[key].activateWindow()
            return
        if key == self.current:
            self.screen.phone.show_controller(None)
        window = PopoutWindow(self, controller)
        self.popouts[key] = window
        self.apply_always_on_top()
        window.show()
        if key == self.current:
            self.show_page(self.page)
        self.refresh_tools()

    def toggle_popout(self):
        controller = self.active()
        if not controller:
            return
        popout = self.popouts.get(controller.instance.id)
        if popout:
            popout.close()
        else:
            self.pop_out(controller)

    def docked(self, controller):
        self.popouts.pop(controller.instance.id, None)
        if controller is self.active() and not self.closing:
            self.screen.phone.show_controller(controller)
            self.show_page(self.page)

    def set_up_browser(self, controller):
        if not controller.on:
            self.toast(_("Start Android first"))
            return
        progress = Progress(self.dialog_parent(), _("Ad-free browser"),
                            _("Getting Firefox from Mozilla, then opening uBlock Origin in it."))
        last = [0.0]

        def report(stage, done, total):
            now = time.monotonic()
            if stage == "download" and now - last[0] < 0.1 and done < total:
                return
            last[0] = now
            if stage == "download":
                text = _("Downloading Firefox · {done:,.0f} of {total:,.0f} MB").format(
                    done=done / 1e6, total=total / 1e6)
                fraction = done / total
            else:
                text, fraction = _("Installing Firefox…"), 1.0
            self.later(lambda: progress.update_progress(text, fraction))

        def finished(_result):
            progress.done(_("One more tap"),
                          _("Firefox is now your browser and it's open on uBlock Origin. Tap "
                            "Add to Firefox, then Add. After that, ads are blocked on every website, YouTube included."))
            if controller is self.active():
                self.show_page("screen")

        self.run(lambda: browser.set_up(controller.emulator, report), finished,
                 lambda error: progress.done(_("Couldn't set up Firefox"), str(error)))

    def check_for_updates(self, manual=False):
        if not (manual or self.prefs["check_updates"]):
            return

        def found(release):
            if not updates.newer(release.version):
                if manual:
                    self.toast(_("Androidbox {version} is the newest version").format(version=VERSION), "good")
                return
            if not manual and self.prefs["skipped_version"] == release.version:
                return
            if self.pending_update and self.pending_update[0].version == release.version:
                return self.offer_update(manual)
            if system.flatpak():
                self.offer_flatpak_update(release)
            elif not (release.installable and system.can_update()):
                self.offer_download_page(release)
            elif self.prefs["auto_update"]:
                self.fetch_update(release, quiet=not manual)
            else:
                self.offer_update_download(release)

        def failed(error):
            if manual:
                self.toast(_("Couldn't reach GitHub. Check your internet connection"), "bad")

        self.run(updates.latest, found, failed)

    def notes_for(self, release):
        return _("\n\nWhat's new:\n{notes}").format(notes=release.notes) if release.notes else ""

    def offer_download_page(self, release):
        # A copy run from source, or a release without a checksum, is downloaded by hand
        modal = Modal(self.dialog_parent(), _("Androidbox {version} is out").format(version=release.version),
                      _("You have {version}. The new version is on GitHub, ready to download.{notes}").format(
                          version=VERSION, notes=self.notes_for(release)))
        modal.action(_("Skip this version"), lambda: self.set_pref("skipped_version", release.version), kind="secondary")
        modal.action(_("Download"), lambda: QDesktopServices.openUrl(QUrl(release.page)))
        modal.open()

    def offer_flatpak_update(self, release):
        # Only Flatpak can replace this copy, and its repository may get a release some time after GitHub does
        command = f"flatpak update {system.FLATPAK_ID}"
        modal = Modal(self.dialog_parent(), _("Androidbox {version} is out").format(version=release.version),
                      _("You have {version}. This copy updates through Flatpak: use your software center, or run "
                        "{command} in a terminal. If nothing is offered yet, the Flatpak hasn't caught up with "
                        "GitHub.{notes}").format(version=VERSION, command=command, notes=self.notes_for(release)))
        modal.action(_("Skip this version"), lambda: self.set_pref("skipped_version", release.version), kind="secondary")
        modal.action(_("Copy command"), lambda: QApplication.clipboard().setText(command))
        modal.open()

    def offer_update_download(self, release):
        modal = Modal(self.dialog_parent(), _("Androidbox {version} is out").format(version=release.version),
                      _("You have {version}. Androidbox can download the new version now, check it against GitHub's "
                        "checksum, and then ask before restarting to install it.{notes}").format(
                            version=VERSION, notes=self.notes_for(release)))
        modal.action(_("Skip this version"), lambda: self.set_pref("skipped_version", release.version), kind="secondary")
        modal.action(_("Download"), lambda: self.fetch_update(release, quiet=False))
        modal.open()

    def fetch_update(self, release, quiet):
        progress = None if quiet else Progress(self.dialog_parent(), _("Androidbox {version}").format(
            version=release.version), _("Downloading the update from GitHub."))
        last = [0.0]

        def report(done, total):
            now = time.monotonic()
            if progress and (now - last[0] >= 0.1 or done >= total):
                last[0] = now
                self.later(lambda: progress.update_progress(
                    _("{done:,.0f} of {total:,.0f} MB").format(done=done / 1e6, total=total / 1e6),
                    done / max(total, 1)))

        def fetched(file):
            if progress:
                progress.close_modal()
            self.pending_update = (release, file)
            self.offer_update(manual=not quiet)

        def failed(error):
            if progress:
                progress.done(_("The update didn't download"),
                              _("{error}. Try again later, or get it from GitHub.").format(error=error))

        self.run(lambda: updates.download(release, report), fetched, failed)

    def offer_update(self, manual=False):
        # Offered once a session, and only where it will be seen: a copy hidden in the tray shows a notice instead
        release, file = self.pending_update
        if self.offered_update == release.version and not manual:
            return
        if not self.isVisible():
            if self.tray_active() and self.offered_update != release.version:
                self.offered_update = release.version
                self.tray.showMessage(_("Androidbox {version} is ready").format(version=release.version),
                                      _("Open Androidbox to install it."),
                                      QSystemTrayIcon.MessageIcon.Information, 8000)
            return
        self.offered_update = release.version
        permission = update_permission()
        body = (_("Androidbox saves your Androids, installs the update and opens again. {permission}{notes}").format(
                    permission=permission, notes=self.notes_for(release))
                if permission else
                _("Androidbox saves your Androids, installs the update and opens again.{notes}").format(
                    notes=self.notes_for(release)))
        modal = Modal(self.dialog_parent(), _("Androidbox {version} is ready").format(version=release.version), body)
        modal.action(_("Later"), kind="secondary")
        modal.action(_("Restart and update"), self.install_update)
        modal.open()

    def install_update(self):
        release, file = self.pending_update
        # Only a cheap check here: it was verified against GitHub's checksum when it finished downloading
        if not (file.is_file() and file.stat().st_size == release.size):
            # The cached installer vanished or was damaged: fetch it again rather than run something unchecked
            self.pending_update = None
            self.offered_update = None
            return self.fetch_update(release, quiet=False)
        # Show something at once; saving the Androids can take several seconds and the window used to just vanish
        progress = Progress(self.dialog_parent(), _("Updating to Androidbox {version}").format(version=release.version),
                            _("Saving your Androids, then installing. Androidbox opens again by itself."))
        progress.update_progress(_("Saving your Androids…"), 1.0)
        try:
            system.install_update(file)
        except (OSError, ValueError) as error:
            self.pending_update = None
            progress.done(_("The update couldn't start"),
                          _("{error}. Get it from GitHub instead.").format(error=error))
            return
        self.quit_app(patience=25, progress=progress)

    def export_controls(self, package):
        file, _filter = QFileDialog.getSaveFileName(self, _("Export game controls"),
                                                    self.folder_for("controls", f"{package}.json"), _(LAYOUT_FILTER))
        if file:
            self.remember_folder("controls", file)
            keymap.export(package, file)
            self.toast(_("Saved the layout to {name}").format(name=Path(file).name), "good")

    def import_controls(self, package):
        file, _filter = QFileDialog.getOpenFileName(self, _("Import game controls"), self.folder_for("controls"),
                                                    _(LAYOUT_FILTER))
        if not file:
            return
        self.remember_folder("controls", file)
        try:
            count = keymap.import_layout(package, file)
        except (OSError, ValueError, TypeError, KeyError):
            self.toast(_("That file isn't a game controls layout"), "bad")
            return
        for phone in [self.screen.phone, *(popout.screen.phone for popout in self.popouts.values())]:
            if phone.package == package:
                phone.load_controls()
        self.controls_changed()
        self.toast(ngettext("Imported {count} control for {package}", "Imported {count} controls for {package}",
                            count).format(count=count, package=package), "good")

    def arrange(self):
        running = [controller for controller in self.controllers.values() if controller.on]
        if not running:
            return
        for controller in running:
            self.pop_out(controller)
        area = self.windowHandle().screen().availableGeometry()
        width = area.width() // len(running)
        for index, controller in enumerate(running):
            window = self.popouts[controller.instance.id]
            window.showNormal()
            extra_width = window.frameGeometry().width() - window.width()
            extra_height = window.frameGeometry().height() - window.height()
            window.resize(width - extra_width, area.height() - extra_height)
            window.move(area.left() + index * width, area.top())

    def get_image(self, controller):
        instance = controller.instance

        def resolved(result):
            packages, licenses = result
            size = sum(package.size for package in packages if not package.installed) / 1e9
            modal = Modal(self.dialog_parent(), _("Download {android}").format(android=instance.android),
                          _("{name} runs {android}, which isn't on this PC yet. It's a {size:.1f} GB "
                            "download from Google, and you only need it once.").format(
                                name=instance.name, android=instance.android, size=size))
            terms = "\n\n".join(licenses.values())
            modal.add(button(_("Read the license"), lambda: show_text(self.dialog_parent(), _("License"), terms),
                             kind="link"))
            modal.cancel()
            modal.action(_("Agree and download"), lambda: self.download_image(controller, packages))
            modal.open()

        self.run(lambda: installer.resolve(instance.api, tools=False), resolved,
                 lambda _error: self.toast(_("Couldn't reach Google. Check your internet connection"), "bad"))

    def redownload_image(self, controller):
        instance = controller.instance
        same_image = [other for other in self.controllers.values() if other.instance.api == instance.api]
        running = [other for other in same_image if other.state not in ("off", "crashed")]
        if running:
            names = ", ".join(other.instance.name for other in running)
            self.toast(_("Stop {names} first: they share this Android image").format(names=names), "bad")
            return

        def resolved(result):
            packages, _ignored = result
            confirm(self.dialog_parent(), _("Redownload {android}?").format(android=instance.android),
                    _("Gets the current version of {android} straight from Google again, replacing the "
                      "copy on this PC. Worth trying if Android reports it isn't Play Protect certified, or "
                      "otherwise seems broken: Google occasionally fixes problems like that in a newer image.").format(
                          android=instance.android),
                    _("Redownload"), lambda: self.download_image(controller, packages, force=True))

        self.run(lambda: installer.resolve(instance.api, tools=False), resolved,
                 lambda _error: self.toast(_("Couldn't reach Google. Check your internet connection"), "bad"))

    def download_image(self, controller, packages, force=False):
        name = controller.instance.android
        subtitle = _("Straight from Google again.") if force else _("Straight from Google. This happens once.")
        progress = Progress(self.dialog_parent(), _("Getting {name}").format(name=name), subtitle)
        last = [0.0]

        def report(package, done, total, stage):
            now = time.monotonic()
            if now - last[0] < 0.1 and done < total:
                return
            last[0] = now
            if stage == "download":
                text = _("Downloading {name} · {done:,.0f} of {total:,.0f} MB").format(
                    name=name, done=done / 1e6, total=total / 1e6)
            elif stage == "verify":
                text = _("Verifying {name}").format(name=name)
            else:
                text = _("Unpacking {name}").format(name=name)
            self.later(lambda: progress.update_progress(text, done / max(total, 1)))

        def installed(_):
            progress.close_modal()
            controller.start()

        self.run(lambda: installer.install(packages, report, force), installed,
                 lambda error: progress.done(_("Download stopped"),
                                             _("{error}. Start the instance again to resume.").format(error=error)))

    def back_up(self, controller):
        if controller.instance.real:
            self.toast(_("That's for Androidbox's own instances, not a connected phone"))
            return
        instance = controller.instance
        if controller.state not in ("off", "crashed"):
            self.toast(_("Stop {name} before backing it up").format(name=instance.name))
            return
        file, _filter = QFileDialog.getSaveFileName(
            self, _("Back up instance"),
            self.folder_for("backups", _("{name} backup.androidbox").format(name=instance.name)),
            _(BACKUP_FILTER))
        if not file:
            return
        self.remember_folder("backups", file)
        progress = Progress(self.dialog_parent(), _("Backing up"),
                            _("Saving {name} to {file}.").format(name=instance.name, file=Path(file).name))
        self.run(lambda: instances.backup(instance, file, self.byte_progress(progress)),
                 lambda _result: progress.done(_("Backup saved"),
                                               _("{name} is saved in {file}. Restore it any time from All instances.").format(
                                                   name=instance.name, file=file)),
                 lambda error: progress.done(_("Backup failed"), str(error)))

    def restore_backup(self):
        file, _filter = QFileDialog.getOpenFileName(self, _("Restore a backup"), self.folder_for("backups"),
                                                    _(BACKUP_FILTER))
        if not file:
            return
        self.remember_folder("backups", file)
        try:
            slot = instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        progress = Progress(self.dialog_parent(), _("Restoring"),
                            _("Unpacking {file}.").format(file=Path(file).name))

        def restored(instance):
            if any(existing.name == instance.name for existing in self.instances):
                instance.name = _("{name} (restored)").format(name=instance.name)
            instances.adopt(self.instances, instance)
            self.add_controller(instance)
            progress.done(_("Restored"), _("{name} is back, with its apps and data.").format(name=instance.name))
            self.select(instance.id)

        self.run(lambda: instances.restore(file, slot, self.byte_progress(progress)), restored,
                 lambda error: progress.done(_("Restore failed"), str(error)))

    def byte_progress(self, progress):
        last = [0.0]

        def report(done, total):
            now = time.monotonic()
            if now - last[0] >= 0.1 or done >= total:
                last[0] = now
                self.later(lambda: progress.update_progress(
                    _("{done:.1f} of {total:.1f} GB").format(done=done / 1e9, total=total / 1e9), done / total))

        return report

    def new_instance(self):
        try:
            instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        modal = Modal(self.dialog_parent(), _("New instance"),
                      _("A separate Android with its own apps, accounts and settings."))
        name = QLineEdit(_("Android {number}").format(number=len(self.instances) + 1))
        name.setMaxLength(32)
        display = QComboBox()
        for preset, (width, height, _density) in instances.RESOLUTIONS.items():
            display.addItem(f"{instances.preset_label(preset)}  ·  {width}×{height}", preset)
        android = QComboBox()
        android.addItem(_("Android 16 (recommended)"), "36")
        android.addItem(_("Android 11 (runs older 32-bit games)"), "30")
        android.addItem(_("Android 4.1 — for OUYA/GameStick games (experimental, slow, no Play Store)"),
                        installer.LEGACY_API)
        storage = QComboBox()
        for size in instances.DISK_SIZES:
            storage.addItem(_("{size} GB  (big games need more)").format(size=size)
                            if size == instances.DISK_SIZES[0] else _("{size} GB").format(size=size), size)
        location, location_row = self.storage_location_picker(self.prefs["default_storage_path"])
        modal.add(label(_("Name"), "Section"))
        modal.add(name)
        saved = profiles.presets()
        start = QComboBox()
        start.addItem(_("Standard settings"), None)
        for values in saved:
            start.addItem(values["name"], values)
        custom = [label(_("Display"), "Section"), display, label(_("Android version"), "Section"), android,
                  label(_("Storage"), "Section"), storage, label(_("Keep its files in"), "Section"), location_row]
        if saved:
            modal.add(label(_("Start from"), "Section"))
            modal.add(start)

            def pick():
                for widget in custom:
                    widget.setVisible(start.currentData() is None)

            start.currentIndexChanged.connect(pick)
        for widget in custom:
            modal.add(widget)
        modal.cancel()
        modal.action(_("Create"), lambda: self.create_instance(name.text(), display.currentData(), android.currentData(),
                                                               start.currentData(), storage.currentData(),
                                                               location.text()))
        modal.open()
        name.setFocus()
        name.selectAll()

    def connect_phone(self):
        """Adds the user's own phone, over USB or Wi-Fi, as an instance that shows and controls its screen"""
        try:
            instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        modal = Modal(self.dialog_parent(), _("Connect your phone"),
                      _("Shows your phone's screen here and lets you use it with your mouse, keyboard, keymaps, "
                        "gamepad and macros. Turn on USB debugging in the phone's Developer options, plug it in, "
                        "and allow this PC when the phone asks."), width=480)
        found = QComboBox()
        status = label(_("Looking for phones…"), "Small", wrap=True)
        known = {instance.device for instance in self.instances if instance.real}

        def look():
            found.clear()
            status.setText(_("Looking for phones…"))

            def listed(phones):
                found.clear()
                for serial, state, name in phones:
                    if serial in known:
                        continue
                    note = {"device": "",
                            "unauthorized": _("  (allow this PC on the phone, then look again)"),
                            "offline": _("  (offline, unplug it and plug it back in)")}.get(
                                state, f"  ({state})")
                    found.addItem(f"{name}  ·  {serial}{note}", (serial, state, name))
                status.setText("" if found.count() else _("No phone found yet. Check the cable and that USB "
                                                          "debugging is on, or connect over Wi-Fi below."))

            self.run(mirror.devices, listed, lambda _error: status.setText(_("adb couldn't list phones")))

        modal.add(label(_("Over USB"), "Section"))
        modal.add(row(found, button(_("Look again"), look, kind="secondary")))
        modal.add(status)
        modal.add(label(_("Over Wi-Fi"), "Section"))
        modal.add(label(_("On the phone, open Developer options, then Wireless debugging. Type the address it shows. "
                          "The first time, tap Pair device with pairing code and type that address and code too."),
                        "Small", wrap=True))
        address = QLineEdit()
        address.setPlaceholderText(_("Address, like 192.168.1.20:41235"))
        pairing = QLineEdit()
        pairing.setPlaceholderText(_("Pairing address (first time only)"))
        code = QLineEdit()
        code.setPlaceholderText(_("Code"))
        code.setMaxLength(6)
        code.setFixedWidth(90)
        modal.add(address)
        fit_placeholder(pairing)
        modal.add(row(pairing, code))
        wifi_status = label("", "Small", wrap=True)
        wifi_status.hide()
        modal.add(wifi_status)
        modal.cancel()
        adding = []

        def add():
            if adding:
                return False
            wifi = address.text().strip()
            if not wifi and pairing.text().strip():
                wifi_status.setText(_("Also type the address from the main Wireless debugging screen in the top box. "
                                      "Its port isn't the pairing one."))
                wifi_status.show()
                return False
            if not wifi and not found.currentData():
                status.setText(_("Pick a phone, or type its Wi-Fi address"))
                return False
            if not wifi and found.currentData()[1] != "device":
                status.setText(_("The phone hasn't allowed this PC yet. Tap Allow on the phone, then look again."))
                return False
            adding.append(True)
            status.setText(_("Connecting…"))

            def work():
                if wifi:
                    if pairing.text().strip() and code.text().strip():
                        ok, message = mirror.pair(pairing.text(), code.text())
                        if not ok:
                            raise OSError(_("Pairing didn't work: {message}").format(message=message))
                    ok, message = mirror.connect(wifi)
                    if not ok:
                        raise OSError(_("Couldn't connect: {message}").format(message=message))
                    serial = wifi if ":" in wifi else f"{wifi}:5555"
                    name = next((name for found_serial, _state, name in mirror.devices() if found_serial == serial),
                                _("Phone"))
                else:
                    serial, _state, name = found.currentData()
                size = mirror.screen_size(serial)
                if not size:
                    raise OSError(_("The phone didn't say its screen size. Unlock it and try again."))
                return serial, name, size

            def done(result):
                adding.clear()
                serial, name, (width, height, density) = result
                modal.close_modal()
                instance = instances.create(self.instances, name, device=serial, width=width, height=height,
                                            density=density, block_ads=False)
                self.add_controller(instance)
                self.select(instance.id)
                self.toast(_("Added {name}. Start it to see its screen.").format(name=instance.name), "good")

            def failed(error):
                adding.clear()
                status.setText("")
                (wifi_status if wifi else status).setText(str(error))
                if wifi:
                    wifi_status.show()

            wifi_status.hide()
            self.run(work, done, failed)
            return False

        modal.action(_("Add phone"), add)
        modal.open()
        look()

    def choose_default_storage(self):
        folder = QFileDialog.getExistingDirectory(self, _("Default location for new instances"),
                                                  self.prefs["default_storage_path"] or str(Path.home()))
        if folder:
            self.set_pref("default_storage_path", folder)
            self.show_page(self.page)

    def clear_default_storage(self):
        self.set_pref("default_storage_path", "")
        self.show_page(self.page)

    def storage_location_picker(self, initial=""):
        default_path = self.prefs["default_storage_path"]
        field = QLineEdit(initial)
        field.setReadOnly(True)
        field.setPlaceholderText(_("The default location") if default_path
                                 else _("The same folder as Androidbox itself"))

        fit_placeholder(field)

        def browse():
            folder = QFileDialog.getExistingDirectory(self, _("Keep this instance's files in"), field.text() or
                                                       default_path or str(Path.home()))
            if folder:
                field.setText(folder)

        choose = button(_("Choose…"), browse, kind="secondary")
        default = button(_("Default"), lambda: field.setText(default_path), kind="secondary")
        return field, row(field, choose, default)

    def create_instance(self, name, display="Phone", api=installer.DEFAULT_API, preset=None,
                        disk=instances.DISK_SIZES[0], storage_path="", select=True, **chosen):
        if preset:
            hardware = {key: preset[key] for key in profiles.PRESET_FIELDS if key in preset}
            if hardware.get("api") not in installer.ANDROID_VERSIONS:
                hardware.pop("api", None)
        else:
            hardware = instances.new_hardware(display, api, disk, **chosen)
        if storage_path:
            hardware["storage_path"] = storage_path
        try:
            instance = instances.create(self.instances, name.strip() or "Android", **hardware)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return None
        self.add_controller(instance)
        if select:
            self.select(instance.id)
        self.toast(_("Created {name}. Its first start takes a little longer.").format(name=instance.name), "good")
        return instance

    def clone_instance(self, controller):
        if controller.instance.real:
            self.toast(_("That's for Androidbox's own instances, not a connected phone"))
            return
        if controller.state not in ("off", "crashed"):
            self.toast(_("Stop {name} before cloning it").format(name=controller.instance.name))
            return
        try:
            slot = instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        self.toast(_("Cloning {name}…").format(name=controller.instance.name))

        def cloned(copy):
            instances.adopt(self.instances, copy)
            self.add_controller(copy)
            self.pages["instances"].refresh()
            self.toast(_("Created {name}").format(name=copy.name), "good")

        def failed(error):
            reason = _("the disk is full") if getattr(error, "errno", None) == 28 else str(error)
            self.toast(_("Couldn't clone {name}: {reason}").format(name=controller.instance.name, reason=reason),
                       "bad")

        self.run(lambda: instances.clone(controller.instance, slot), cloned, failed)

    def delete_instance(self, controller):
        instance = controller.instance

        def delete():
            # Stopping can take a while, and a second click used to start a second delete
            if instance.id in self.deleting:
                return
            self.deleting.add(instance.id)

            def stopped():
                instances.forget(self.instances, instance)
                self.remove_controller(controller)
                self.select(None)
                self.run(lambda: instances.erase(instance), erased, erased)

            def erased(_result=None):
                self.deleting.discard(instance.id)
                if not instance.real and instance.folder.exists():
                    # Usually another program still has a file open. The instance is gone from the list either way
                    self.toast(_("Deleted {name}, but some of its files are still in {folder}. "
                                 "Delete that folder yourself once nothing is using it").format(
                                     name=instance.name, folder=instance.folder), "bad")
                    return
                self.toast((_("Removed {name}") if instance.real else _("Deleted {name}")).format(
                    name=instance.name), "good")

            popout = self.popouts.get(instance.id)
            if popout:
                popout.close()
            self.toast((_("Removing {name}…") if instance.real else _("Deleting {name}…")).format(
                name=instance.name))
            controller.stop(then=stopped)

        if instance.real:
            confirm(self.dialog_parent(), _("Remove {name}?").format(name=instance.name),
                    _("Androidbox stops showing this phone and "
                      "takes it off the list. Nothing on the phone is touched."), _("Remove"), delete, danger=True)
            return
        confirm(self.dialog_parent(), _("Delete {name}?").format(name=instance.name),
                _("This removes the instance with all of its apps "
                  "and data. This can't be undone."), _("Delete"), delete, danger=True)

    def rename(self, controller, text):
        text = text.strip()
        if not text or text == controller.instance.name:
            return
        controller.instance.name = text
        controller.save()
        self.instance_buttons[controller.instance.id].update()
        self.update_header()
        popout = self.popouts.get(controller.instance.id)
        if popout:
            popout.refresh()

    def update_live(self):
        # Pictures and meters in the sidebar cards, the header and the instance grid, without rebuilding any
        if self.unseen():
            return
        for key, item in self.instance_buttons.items():
            controller = self.controllers.get(key)
            if controller:
                usage = controller.usage
                item.set_live(controller.thumb, _("{cpu:.0f}%  ·  {ram:.1f} GB").format(cpu=usage[0], ram=usage[1])
                              if usage else "")
        self.update_stats()
        if self.page == "instances":
            self.pages["instances"].update_live()

    def logo_clicked(self):
        now = time.monotonic()
        self.logo_taps = [tap for tap in self.logo_taps if now - tap < 4] + [now]
        if len(self.logo_taps) >= fun.LOGO_CLICKS:
            self.logo_taps = []
            self.toast(_(random.choice(fun.LOGO_QUIPS)))

    def listen_for_konami(self, listening):
        # A filter on the whole app has Python look at every event there is: each frame, timer tick and mouse
        # move. It is only wanted on the one page, so it comes off while a game is on screen
        if listening != self.konami_listening:
            self.konami_listening = listening
            app = QApplication.instance()
            app.installEventFilter(self) if listening else app.removeEventFilter(self)

    def eventFilter(self, watched, event):
        if watched is getattr(self, "header", None):
            if event.type() == QEvent.Type.Resize:
                self.fit_header()
            return False
        # Up, up, down, down, left, right, left, right, B, A, on the instances page, where no game is listening
        if event.type() == QEvent.Type.KeyPress and self.page == "instances" and self.isActiveWindow():
            key = event.key()
            self.konami = self.konami + 1 if key == fun.KONAMI[self.konami] else int(key == fun.KONAMI[0])
            if self.konami == len(fun.KONAMI):
                self.konami = 0
                self.easter_egg("konami")
        return False

    def easter_egg(self, phrase):
        message = fun.SECRETS.get(phrase, "")
        self.toast(_(message) if message else "")
        if phrase in fun.CONFETTI:
            fun.rain(self)
        if phrase == "do a barrel roll":
            live = self.live()
            if live:
                live.rotate()
                QTimer.singleShot(1200, live.rotate)
            else:
                fun.rain(self)

    def palette_commands(self):
        commands = []
        controller = self.active()
        live = self.live()

        def add(title, kind, action):
            commands.append((title, kind, action))

        if controller:
            for name in ("screen", "controls", "macros", "library", "settings"):
                add(_("Go to {page}").format(page=_(PAGES[name][1])), _("Page"),
                    lambda name=name: self.show_page(name))
        add(_("Go to All instances"), _("Page"), lambda: self.select(None))
        add(_("Go to Profile"), _("Page"), lambda: self.show_page("profile"))
        add(_("Remote play"), _("Setting"), lambda: show_link(self) if self.remote.running else self.select(None))
        if self.prefs["game_list"]:
            add(_("Go to Game list"), _("Page"), lambda: self.show_page("gamelist"))
        for other in self.controllers.values():
            name = other.instance.name
            add(_("Open {name}").format(name=name), _("Instance"), lambda other=other: self.select(other.instance.id))
            if other.state in ("off", "crashed"):
                add(_("Start {name}").format(name=name), _("Instance"), other.start)
            elif other.state == "on":
                add(_("Stop {name}").format(name=name), _("Instance"), other.stop)
                add(_("Restart {name}").format(name=name), _("Instance"), other.restart)
        for title, method, needs_live in (
                (_("Take a screenshot"), "screenshot", True), (_("Record the screen"), "toggle_video", True),
                (_("Rotate the screen"), "rotate", True), (_("Full screen"), "toggle_fullscreen", False),
                (_("Open in its own window"), "toggle_popout", False), (_("Install apps"), "choose_apps", False),
                (_("Add files to Downloads"), "choose_files", False),
                (_("Save files from Android"), "pull_files", True),
                (_("Set location"), "choose_location", True), (_("Shake the device"), "shake", True),
                (_("Game controls on or off"), "toggle_game_controls", False),
                (_("Edit game controls"), "edit_controls", False), (_("Record a macro"), "record_macro", True),
                (_("Eco mode on or off"), "toggle_eco", False), (_("Mute on or off"), "toggle_mute", False),
                (_("Sync input on or off"), "toggle_sync", False), (_("Keep Androidbox on top"), "toggle_pin", False),
                (_("Show or hide the inspector"), "toggle_inspector", False)):
            if live or not needs_live:
                add(title, _("Action"), getattr(self, method))
        if controller:
            page = self.pages["settings"]
            page.refresh(controller)
            for title in page.titles():
                add(title, _("Setting"), lambda title=title: (self.show_page("settings"), page.search(title)))
            if live:
                for state in controller.emulator.snapshots():
                    add(_("Load the saved state {state}").format(state=state), _("Saved state"),
                        lambda state=state: self.load_snapshot(controller, state))
                for macro in macros.load():
                    add(_("Play the macro {name}").format(name=macro["name"]), _("Macro"),
                        lambda name=macro["name"]: controller.run_macro_named(name))
        return commands

    def open_palette(self):
        Palette(self.dialog_parent(), self.palette_commands(), fun.secret_key, self.easter_egg).open()

    def run_schedule(self):
        # Starts and stops instances at the times they were given, once for each time it comes round
        now = time.localtime()
        clock, stamp = time.strftime("%H:%M", now), time.strftime("%Y-%m-%d %H:%M", now)
        for controller in self.controllers.values():
            instance = controller.instance
            for kind, at, action in (("start", instance.start_at, controller.start),
                                     ("stop", instance.stop_at, controller.stop)):
                if at == clock and self.scheduled.get((instance.id, kind)) != stamp:
                    self.scheduled[(instance.id, kind)] = stamp
                    action()
                    self.toast((_("Started {name} on schedule") if kind == "start"
                                else _("Stopped {name} on schedule")).format(name=instance.name))

    def set_automation(self, controller, **changes):
        for key, value in changes.items():
            setattr(controller.instance, key, value)
        controller.save()

    def set_time(self, controller, key, text):
        text = text.strip()
        found = re.fullmatch(r"([01]?\d|2[0-3])[:.]([0-5]\d)", text)
        if text and not found:
            self.toast(_("Use a time like 08:30, in 24-hour form"), "bad")
            self.refresh_settings()
            self.refresh_tools()
            return
        self.set_automation(controller, **{key: f"{int(found[1]):02d}:{found[2]}" if found else ""})
        self.refresh_settings()
        self.refresh_tools()

    def save_snapshot(self, controller):
        if not controller.on:
            self.toast(_("Start Android first"), "bad")
            return

        def submit(text):
            name = emulator.snapshot_name(text)
            if name in controller.emulator.snapshots():
                self.toast(_("There is already a state called {name}. Delete it first").format(name=name), "bad")
                return False
            self.toast(_("Saving {name}…").format(name=name))
            self.run(lambda: controller.emulator.save_snapshot(name),
                     lambda ok: self.snapshot_done(ok, _("Saved the state {name}").format(name=name),
                                                   _("Couldn't save the state")))

        self.ask(_("Save the current state"),
                 _("Keeps this instance exactly as it is now: its apps, its data and what's "
                   "on screen. Load it later to come back to this moment."),
                 _("Before the next level"), _("Save"), submit)

    def snapshot_done(self, ok, success, failure):
        self.toast(success if ok else failure, "good" if ok else "bad")
        self.refresh_settings()
        # Saved states are also listed in the side panel beside the screen
        self.refresh_tools()

    def load_snapshot(self, controller, name):
        if not name or not controller.on:
            self.toast(_("Start Android first"), "bad")
            return

        def load():
            self.toast(_("Loading {name}…").format(name=name))
            self.run(lambda: controller.emulator.load_snapshot(name),
                     lambda ok: self.snapshot_done(ok, _("Back to {name}").format(name=name),
                                                   _("Couldn't load that state")))

        confirm(self.dialog_parent(), _("Go back to {name}?").format(name=name),
                _("Everything done in this instance since it was saved "
                  "is lost, unless you save the current state first."), _("Load it"), load)

    def delete_snapshot(self, controller, name):
        if not name:
            return

        def remove():
            if controller.on:
                return controller.emulator.delete_snapshot(name)
            # With Android off there is no console to ask, and a saved state is just a folder
            shutil.rmtree(controller.instance.folder / "snapshots" / name, ignore_errors=True)
            return True

        confirm(self.dialog_parent(), _("Delete {name}?").format(name=name),
                _("The saved state is removed for good."), _("Delete"),
                lambda: self.run(remove, lambda ok: self.snapshot_done(ok, _("Deleted {name}").format(name=name),
                                                                       _("Couldn't delete that state"))), danger=True)

    def collect_diagnostics(self, controller):
        instance = controller.instance
        file, _filter = QFileDialog.getSaveFileName(self, _("Save diagnostics"),
                                                    self.folder_for("diagnostics", f"{instance.name} diagnostics.zip"),
                                                    _("Zip files (*.zip)"))
        if not file:
            return
        self.remember_folder("diagnostics", file)
        self.toast(_("Collecting diagnostics…"))

        def done(problems):
            if problems:
                self.toast(ngettext("Saved {file}. Found {count} known problem: open summary.txt first",
                                    "Saved {file}. Found {count} known problems: open summary.txt first",
                                    problems).format(file=Path(file).name, count=problems), "good")
            else:
                self.toast(_("Saved {file}. No known problems in the log").format(file=Path(file).name), "good")

        self.run(lambda: diagnostics.collect(controller.emulator, file), done,
                 lambda error: self.toast(_("Couldn't save diagnostics: {error}").format(error=error), "bad"))

    def set_hardware(self, controller, **changes):
        # A text box reports "finished" whenever it loses focus, changed or not
        if all(getattr(controller.instance, key) == value for key, value in changes.items()):
            return
        for key, value in changes.items():
            setattr(controller.instance, key, value)
        controller.save()
        if controller.state in ("on", "booting"):
            self.toast(_("Saved. Restart Android to use it"))

    def test_proxy(self, text):
        self.toast(_("Testing the proxy…"))
        self.run(lambda: instances.test_proxy(text),
                 lambda result: self.toast(result[1], "good" if result[0] else "bad"),
                 lambda error: self.toast(_("Couldn't test the proxy: {error}").format(error=error), "bad"))

    def set_resolution(self, controller, preset):
        width, height, density = instances.RESOLUTIONS[preset]
        self.set_hardware(controller, width=width, height=height, density=density)

    def pick_display(self, controller, value):
        if value == "custom":
            self.custom_resolution(controller)
        elif value != "Custom":
            self.set_resolution(controller, value)

    def custom_resolution(self, controller):
        instance = controller.instance
        modal = Modal(self.dialog_parent(), _("Custom display"),
                      _("Any size from 320 to 3840 pixels. Density is how large things look: 160 is small, 420 is a "
                        "phone and 640 is huge."))
        fields = {key: QLineEdit(str(getattr(instance, key))) for key in instances.SIZE_LIMITS}
        modal.add(label(_("Width and height, in pixels"), "Section"))
        modal.add(row(fields["width"], fields["height"]))
        modal.add(label(_("Density, in dpi"), "Section"))
        modal.add(fields["density"])

        def apply():
            try:
                values = {key: int(field.text()) for key, field in fields.items()}
            except ValueError:
                self.toast(_("Use whole numbers"), "bad")
                return False
            for key, (low, high) in instances.SIZE_LIMITS.items():
                if not low <= values[key] <= high:
                    field_names = {"width": _("Width"), "height": _("Height"), "density": _("Density")}
                    self.toast(_("{field} has to be between {low} and {high}").format(
                        field=field_names[key], low=low, high=high), "bad")
                    return False
            self.set_hardware(controller, **values)

        modal.cancel()
        modal.action(_("Use this display"), apply)
        modal.closed.connect(self.refresh_settings)
        modal.open()

    def refresh_settings(self):
        if self.page == "settings" and self.active():
            self.show_page("settings")

    def set_storage(self, controller, size):
        instance = controller.instance
        if size == instance.disk:
            return

        def erase():
            instance.disk = size
            instance.wipe_next = True
            controller.save()
            if controller.state in ("on", "booting"):
                controller.stop(then=controller.start)
            else:
                self.toast(_("{name} gets {size} GB the next time it starts").format(
                    name=instance.name, size=size))

        modal = confirm(self.dialog_parent(), _("Change storage?"),
                        _("{name} gets {size} GB, which erases every "
                          "app and all data on it. This can't be undone.").format(name=instance.name, size=size),
                        _("Erase and change"), erase, danger=True)
        modal.closed.connect(self.refresh_settings)

    def ask(self, title, text, default, action, submit):
        modal = Modal(self.dialog_parent(), title, text)
        field = QLineEdit(default)
        field.setMaxLength(profiles.NAME_LIMIT)
        modal.add(field)
        modal.cancel()
        modal.action(action, lambda: submit(field.text()))
        modal.open()
        field.setFocus()
        field.selectAll()

    def edit_mirrors(self, then=None):
        modal = Modal(self.dialog_parent(), _("Download mirrors"),
                      _("Other places to get Android from when Google's servers are slow or blocked, one web address "
                        "per line. They're tried in order after Google. Downloads are still checked against the "
                        "checksums in the package list, whichever source they came from. Example: "
                        "https://mirrors.cloud.tencent.com/AndroidSDK/"))
        field = QPlainTextEdit("\n".join(self.prefs["mirrors"]))
        field.setPlaceholderText("https://mirrors.cloud.tencent.com/AndroidSDK/")
        field.setMinimumHeight(110)
        modal.add(field)
        modal.cancel()

        def save():
            lines = [line.strip() for line in field.toPlainText().splitlines() if line.strip()]
            valid = [mirror for mirror in map(installer.normalize_mirror, lines) if mirror]
            if len(valid) < len(lines):
                self.toast(_("Skipped lines that aren't web addresses starting with http:// or https://"), "bad")
            self.set_pref("mirrors", valid)
            self.toast(ngettext("Using {count} mirror after Google", "Using {count} mirrors after Google",
                                len(valid)).format(count=len(valid)) if valid
                       else _("Downloading from Google only"), "good")
            if then:
                then()

        modal.action(_("Save"), save)
        modal.open()
        field.setFocus()

    def show_profile_name(self):
        name = profiles.active()
        self.profile_chip.show_profile(name, instances.initials(name))

    def open_profile_menu(self):
        menu = QMenu(self)
        current = profiles.active()
        for name in profiles.names():
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name == current)
            action.triggered.connect(lambda _=False, target=name: self.switch_profile(target))
        menu.addSeparator()
        menu.addAction(_("Manage profiles…"), lambda: self.show_page("profile"))
        menu.exec(self.profile_chip.mapToGlobal(QPoint(0, self.profile_chip.height() + 4)))

    def phones(self):
        return [self.screen.phone, *(popout.screen.phone for popout in self.popouts.values())]

    def reload_profile(self):
        for phone in self.phones():
            phone.finish_editing()
        self.prefs = settings.load()
        macros.forget()
        for phone in self.phones():
            phone.load_controls()
        for controller in self.controllers.values():
            controller.macros_changed.emit()
        self.update_mirrors()
        self.show_profile_name()
        self.refresh_tools()
        for popout in self.popouts.values():
            popout.refresh_tools()
        if self.page in GLOBAL_PAGES or self.active():
            self.show_page(self.page)

    def watch_profile(self):
        # Looked at again as soon as the window is back, so nothing is missed
        if self.unseen() or any(phone.editing for phone in self.phones()):
            return
        if profiles.changed_outside():
            self.reload_profile()
            self.toast(_("Your profile was updated from another PC"))

    def switch_profile(self, name):
        if name == profiles.active():
            return
        profiles.activate(name)
        self.reload_profile()
        self.toast(_("Switched to {name}").format(name=name), "good")

    def new_profile(self):
        def submit(text):
            try:
                name = profiles.create(text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.switch_profile(name)

        self.ask(_("New profile"), _("Start fresh with your own game controls, macros and presets."), "", _("Create"),
                 submit)

    def rename_profile(self, name):
        def submit(text):
            try:
                profiles.rename(name, text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.reload_profile()

        self.ask(_("Rename profile"), _("A new name for {name}.").format(name=name), name, _("Rename"), submit)

    def duplicate_profile(self, name):
        def submit(text):
            try:
                profiles.duplicate(name, text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.pages["profile"].refresh()
            self.toast(_("Created {name}").format(name=text.strip()), "good")

        self.ask(_("Duplicate profile"), _("Copy {name} with all of its layouts, macros and presets.").format(name=name),
                 profiles.unique(_("{name} copy").format(name=name)), _("Duplicate"), submit)

    def delete_profile(self, name):
        if len(profiles.names()) < 2:
            self.toast(_("Keep at least one profile"), "bad")
            return
        layouts, saved, presets = profiles.summary(name)

        def delete():
            if name == profiles.active():
                profiles.activate(next(other for other in profiles.names() if other != name))
                self.reload_profile()
            try:
                profiles.delete(name)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return
            self.pages["profile"].refresh()
            self.toast(_("Deleted {name}").format(name=name), "good")

        message = (_("This removes its {layouts} game layouts, {saved} macros "
                     "and {presets} presets. This can't be undone. It is deleted on every PC that syncs it.")
                   if profiles.syncing() else
                   _("This removes its {layouts} game layouts, {saved} macros "
                     "and {presets} presets. This can't be undone.")).format(
                         layouts=layouts, saved=saved, presets=presets)
        confirm(self.dialog_parent(), _("Delete {name}?").format(name=name), message, _("Delete"), delete, danger=True)

    def export_profile(self, name):
        file, _filter = QFileDialog.getSaveFileName(self, _("Export profile"),
                                                    self.folder_for("profiles", f"{name}{profiles.EXTENSION}"),
                                                    _(PROFILE_FILTER).format(ext=profiles.EXTENSION))
        if file:
            self.remember_folder("profiles", file)
            profiles.export(name, file)
            self.toast(_("Saved {name} to {file}").format(name=name, file=Path(file).name), "good")

    def import_profile(self):
        file, _filter = QFileDialog.getOpenFileName(self, _("Import a profile"), self.folder_for("profiles"),
                                                    _(PROFILE_FILTER).format(ext=profiles.EXTENSION))
        if not file:
            return
        self.remember_folder("profiles", file)
        try:
            name = profiles.import_profile(file)
        except (OSError, ValueError) as error:
            self.toast(str(error), "bad")
            return
        self.pages["profile"].refresh()
        self.toast(_("Imported {name}. Switch to it whenever you like").format(name=name), "good")

    def choose_sync_folder(self):
        start = profiles.sync_folder() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, _("Choose a sync folder"), start)
        if not folder or Path(folder) == Path(profiles.sync_folder() or "."):
            return
        try:
            uploaded, found = profiles.start_sync(folder)
        except OSError as error:
            self.toast(_("Couldn't use that folder: {error}").format(error=error), "bad")
            return
        self.reload_profile()
        folder_name = Path(folder).name
        if uploaded and found:
            added = ngettext("added {count} profile from this PC", "added {count} profiles from this PC",
                             uploaded).format(count=uploaded)
            existing = ngettext("found {count} profile already there", "found {count} profiles already there",
                                found).format(count=found)
            text = _("Syncing through {folder}: {first}, {second}").format(folder=folder_name, first=added,
                                                                           second=existing)
        elif uploaded:
            added = ngettext("added {count} profile from this PC", "added {count} profiles from this PC",
                             uploaded).format(count=uploaded)
            text = _("Syncing through {folder}: {detail}").format(folder=folder_name, detail=added)
        elif found:
            existing = ngettext("found {count} profile already there", "found {count} profiles already there",
                                found).format(count=found)
            text = _("Syncing through {folder}: {detail}").format(folder=folder_name, detail=existing)
        else:
            text = _("Syncing through {folder}").format(folder=folder_name)
        self.toast(text, "good")

    def stop_syncing(self):
        try:
            profiles.stop_sync()
        except OSError as error:
            self.toast(_("Couldn't copy your profiles back: {error}").format(error=error), "bad")
            return
        self.reload_profile()
        self.toast(_("Sync is off. This PC keeps its own copy of your profiles"), "good")

    def save_preset(self, controller):
        instance = controller.instance

        def submit(text):
            try:
                name = profiles.save_preset(text, instance)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.toast(_("Saved the preset {name} to {profile}").format(name=name, profile=profiles.active()), "good")

        self.ask(_("Save as a preset"), _("Name it, and it shows up when you create an instance."), instance.name,
                 _("Save"), submit)

    def delete_preset(self, name):
        profiles.delete_preset(name)
        self.pages["profile"].refresh()

    def stop_all(self):
        for controller in self.controllers.values():
            controller.stop()

    def start_all(self):
        for controller in self.controllers.values():
            controller.start()

    def groups(self):
        return sorted({c.instance.group for c in self.controllers.values() if c.instance.group}, key=str.lower)

    def in_group(self, group):
        return [c for c in self.controllers.values() if c.instance.group.lower() == group.lower()]

    def start_group(self, group):
        for controller in self.in_group(group):
            controller.start()

    def stop_group(self, group):
        for controller in self.in_group(group):
            controller.stop()

    def play_macro_on_group(self, group, macro):
        playing, skipped = [], []
        for controller in self.in_group(group):
            reason = controller.macro_problem(macro)
            if reason:
                skipped.append(_("{name} ({reason})").format(name=controller.instance.name, reason=reason))
            else:
                controller.play_macro(macro)
                playing.append(controller)
        if not playing:
            self.toast(_("{macro} didn't play: {skipped}").format(macro=macro["name"], skipped=", ".join(skipped)),
                       "bad")
            return
        if skipped:
            text = ngettext("Playing {macro} on {count} instance in {group}. Skipped {skipped}",
                            "Playing {macro} on {count} instances in {group}. Skipped {skipped}",
                            len(playing)).format(macro=macro["name"], count=len(playing), group=group,
                                                 skipped=", ".join(skipped))
        else:
            text = ngettext("Playing {macro} on {count} instance in {group}",
                            "Playing {macro} on {count} instances in {group}",
                            len(playing)).format(macro=macro["name"], count=len(playing), group=group)
        self.toast(text, "text" if skipped else "good")

    def stop_macro_on_group(self, group, name):
        for controller in self.in_group(group):
            if controller.playing == name:
                controller.stop_macro()

    def set_group(self, controller, text):
        text = " ".join(text.split())
        if text == controller.instance.group:
            return
        # The same group typed another way joins it rather than starting a second one
        text = next((group for group in self.groups() if group.lower() == text.lower()), text)
        self.set_automation(controller, group=text)
        if self.page == "instances":
            self.show_page("instances")

    def apply_template(self, package, name):
        def apply():
            keymap.save(package, keymap.template(name))
            for phone in self.phones():
                if phone.package == package:
                    phone.load_controls()
            self.controls_changed()
            self.toast(_("Started from the {name} layout. Move each control onto the game's button").format(name=name),
                       "good")

        if keymap.load(package):
            confirm(self.dialog_parent(), _("Replace this game's controls?"),
                    _("The {name} layout takes the place of the controls you set up for {package}.").format(
                        name=name, package=package), _("Replace"), apply, danger=True)
        else:
            apply()

    def offer_game_setup(self, controller):
        # Once per game: when a game on the list opens and you haven't set it up yourself, offer the list's setup
        package = controller.package
        if not package or not self.prefs["game_list"] or package in self.prefs["game_list_offered"]:
            return
        listed = gamelist.entry(package)
        if not listed or not (listed.get("fps") or listed.get("controls")):
            return
        if keymap.load(package) or profiles.game(package).get("fps"):
            return
        self.set_pref("game_list_offered", [*self.prefs["game_list_offered"], package][-500:])
        has_fps, has_controls = bool(listed.get("fps")), bool(listed.get("controls"))
        if has_fps and has_controls:
            text = _("The game list has a frame rate and controls for {name}. Use them?").format(name=listed["name"])
        elif has_fps:
            text = _("The game list has a frame rate for {name}. Use them?").format(name=listed["name"])
        else:
            text = _("The game list has controls for {name}. Use them?").format(name=listed["name"])
        self.offer.show_offer(text, _("Use them"), lambda: self.use_game_setup(controller, package))

    def open_link(self, url):
        QDesktopServices.openUrl(QUrl(url))

    def open_in_play(self, controller, package):
        def opened(result):
            code, output = result
            if code != 0:
                detail = output.splitlines()[-1] if output else _("no answer")
                self.toast(_("Google Play didn't open: {error}").format(error=detail), "bad")
                return
            self.select(controller.instance.id)

        self.run(lambda: controller.emulator.open_url(gamelist.play_link(package)), opened,
                 lambda error: self.toast(_("Google Play didn't open: {error}").format(error=error), "bad"))

    def create_for_game(self, package):
        # A new instance with the setup the game list suggests for this game, within what this PC has
        listed = gamelist.entry(package)
        if not listed or not listed.get("instance"):
            return
        settings, less = gamelist.instance_settings(listed)
        taken = {controller.instance.name.lower() for controller in self.controllers.values()}
        name = listed["name"][:instances.NAME_LIMIT].strip()
        number = 2
        while name.lower() in taken:
            suffix = f" {number}"
            name = listed["name"][:instances.NAME_LIMIT - len(suffix)].strip() + suffix
            number += 1
        instance = self.create_instance(name, **settings)
        if instance and less:
            items = _(" and ").join(less)
            self.toast(_("Created {name} with {items}, as much as this PC can spare").format(
                name=instance.name, items=items), "good")

    def use_game_setup(self, controller, package):
        listed = gamelist.entry(package)
        if not listed:
            return

        def apply():
            changed = gamelist.apply(listed)
            for phone in self.phones():
                if phone.package == package:
                    phone.load_controls()
            for each in self.controllers.values():
                if each.package == package:
                    each.refresh_frame_rate()
            self.controls_changed()
            if self.page in ("library", "gamelist") and (self.active() or self.page == "gamelist"):
                self.show_page(self.page)
            if "frame rate" in changed and "controls" in changed:
                text = _("Using the game list's frame rate and controls for {name}").format(name=listed["name"])
            elif "frame rate" in changed:
                text = _("Using the game list's frame rate for {name}").format(name=listed["name"])
            else:
                text = _("Using the game list's controls for {name}").format(name=listed["name"])
            self.toast(text, "good")

        if listed.get("controls") and keymap.load(package):
            confirm(self.dialog_parent(), _("Replace this game's controls?"),
                    _("The game list's layout takes the place of the controls you set up for {name}. "
                      "Export yours first on the Controls page if you want to keep them.").format(name=listed["name"]),
                    _("Replace"), apply, danger=True)
        else:
            apply()

    def track_play(self, controller):
        # With drafts on, a game's time in front is noted when it leaves, with any crash Android logged meanwhile
        key = controller.instance.id
        drafting = self.prefs["game_list"] and self.prefs["game_list_drafts"]
        package = controller.package if controller.state == "on" and drafting else None
        current = self.sessions.get(key)
        if current and current[0] == package:
            return
        self.sessions.pop(key, None)
        if current:
            self.end_play(controller, *current)
        if package and gamelist.PACKAGE.match(package):
            self.sessions[key] = (package, time.monotonic())

    def end_play(self, controller, package, started):
        seconds = time.monotonic() - started
        api = controller.instance.api
        alive = controller.on
        known = controller.apps

        def look():
            # Only apps you installed count: the launcher, Settings and Google Play come with Android
            # The Apps page's list can predate a game installed since, so a game missing from it is looked up
            apps = known if known and package in known or not alive else controller.emulator.apps()
            apps = apps or []
            crashes = gamelist.crash_lines(controller.emulator.crash_log(), package) if alive else []
            return package in apps, crashes

        def noted(result):
            installed, crashes = result
            if not installed:
                return
            record = gamelist.record_play(package, api, seconds, crashes)
            if not (self.prefs["game_list"] and self.prefs["game_list_drafts"]) or record.get("offered") \
                    or not gamelist.worth_reporting(record) or self.offer.isVisible():
                return
            gamelist.mark(package, api, "offered")
            listed = gamelist.entry(package)
            name = listed["name"] if listed else app_name(package)
            self.offer.show_offer(
                _("The game list doesn't say how {name} runs on {android} yet. Add what you saw?").format(
                    name=name, android=gamelist.android_name(api)),
                _("Draft it"), lambda: self.share_to_game_list(api, package, name, record))

        self.run(look, noted, lambda _: None)

    def share_to_game_list(self, api, package, name, record=None):
        text = (_("Makes an entry with how this game runs here, its frame rate and its controls, for the game "
                  "list on GitHub. Only share what you have checked yourself. "
                  "Androidbox filled in what it saw while you played; change anything that's wrong.")
                if record else
                _("Makes an entry with how this game runs here, its frame rate and its controls, for the game "
                  "list on GitHub. Only share what you have checked yourself."))
        modal = Modal(self.dialog_parent(), _("Share to the game list"), text, width=520)
        title = QLineEdit(name)
        title.setMaxLength(gamelist.NAME_LIMIT)
        works = QComboBox()
        for value, words in gamelist.WORKS.items():
            works.addItem(_(words), value)
        notes = QLineEdit(gamelist.guess_notes(record) if record else "")
        notes.setMaxLength(gamelist.NOTES_LIMIT)
        notes.setPlaceholderText(_("Anything worth knowing: a setting to change, what doesn't work"))
        if record:
            works.setCurrentIndex(works.findData(gamelist.guess_works(record)))
        # The instance it ran on can go in as a suggestion, when that is the one on this Android version
        here = self.active()
        suggestion = gamelist.suggestion_from(here.instance) if here and not here.instance.real \
            and here.instance.api == api else None
        suggest = QComboBox()
        suggest.addItem(_("Don't suggest an instance"), None)
        if suggestion:
            words = gamelist.instance_summary({"instance": suggestion})
            suggest.addItem(_("Suggest {name}'s setup: {summary}").format(name=here.instance.name, summary=words),
                            suggestion)
        modal.add(label(_("Name"), "Section"))
        modal.add(title)
        modal.add(label(_("How it runs on {android}").format(android=gamelist.android_name(api)), "Section"))
        modal.add(works)
        modal.add(label(_("Notes"), "Section"))
        modal.add(notes)
        if suggestion:
            modal.add(label(_("Instance"), "Section"))
            modal.add(suggest)
        modal.cancel()

        def made():
            entry = gamelist.entry_for(package, title.text() or name, works.currentData(), notes.text(),
                                       android=api, fps=profiles.game(package).get("fps", 0),
                                       instance=suggest.currentData())
            wrong = gamelist.problems(entry)
            if wrong:
                self.toast(wrong[0], "bad")
                return None
            return entry

        def finished():
            gamelist.mark(package, api, "done")
            if self.page == "gamelist":
                self.show_page("gamelist")

        def send():
            entry = made()
            if not entry:
                return False
            self.open_link(gamelist.propose_link(entry))
            finished()
            self.toast(_("GitHub opened with the entry filled in. Commit it there to open the pull request"), "good")

        def save():
            entry = made()
            if not entry:
                return False
            file, _filter = QFileDialog.getSaveFileName(self, _("Save the game list entry"),
                                                        self.folder_for("game_list", f"{package}.json"),
                                                        _(LAYOUT_FILTER))
            if not file:
                return False
            self.remember_folder("game_list", file)
            Path(file).write_text(json.dumps(entry, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            finished()
            done = Modal(self.dialog_parent(), _("Saved"),
                         _("{file} is ready. Add it to the games folder on GitHub in a pull request, or "
                           "upload it there with Add file, and it shows up for everyone once it is merged.").format(
                               file=Path(file).name))
            done.cancel(_("Close"))
            done.action(_("Open the games folder"), lambda: self.open_link(gamelist.CONTRIBUTE))
            done.open()

        modal.action(_("Save file…"), save, kind="secondary")
        modal.action(_("Send on GitHub"), send)
        modal.open()

    def set_game_fps(self, controller, package, fps):
        profiles.set_game(package, fps=fps)
        if controller.package == package:
            controller.refresh_frame_rate()

    def stop_app(self, controller, package):
        def finished(ok):
            if ok:
                controller.running.discard(package)
                if self.page == "library" and self.active() is controller:
                    self.show_page("library")
            name = app_name(package)
            self.toast((_("Stopped {name}") if ok else _("Couldn't stop {name}")).format(name=name),
                       "good" if ok else "bad")

        self.run(lambda: controller.emulator.force_stop(package), finished)

    def pick_apps(self, controller):
        files, _filter = QFileDialog.getOpenFileNames(self, _("Install apps"), self.folder_for("apps"),
                                                      _("Android apps (*.apk *.apkm *.xapk *.apks);;All files (*)"))
        self.remember_folder("apps", files)
        if files:
            controller.open_files(files)

    def stop_all_apps(self, controller):
        packages = sorted(controller.running)

        def stop():
            return sum(1 for package in packages if controller.emulator.force_stop(package))

        def finished(count):
            controller.running.clear()
            if self.page == "library" and self.active() is controller:
                self.show_page("library")
            self.toast(ngettext("Stopped {count} app", "Stopped {count} apps", count).format(count=count), "good")

        self.run(stop, finished)

    def clear_app_data(self, controller, package):
        def clear():
            def finished(ok):
                controller.running.discard(package)
                name = app_name(package)
                self.toast((_("Cleared {name}'s data") if ok else _("Couldn't clear {name}")).format(name=name),
                           "good" if ok else "bad")

            self.run(lambda: controller.emulator.clear_data(package), finished)

        confirm(self.dialog_parent(), _("Clear {name}'s data?").format(name=app_name(package)),
                _("Its saved games, settings and sign-ins on this instance are erased. The app stays installed."),
                _("Clear data"), clear, danger=True)

    def uninstall_app(self, controller, package):
        def uninstall():
            def finished(ok):
                controller.apps = None
                if self.page == "library":
                    self.show_page("library")
                text = _("Removed {name}").format(name=app_name(package)) if ok else \
                    _("Couldn't remove {package}").format(package=package)
                self.toast(text, "good" if ok else "bad")

            self.run(lambda: controller.emulator.uninstall(package), finished)

        confirm(self.dialog_parent(), _("Uninstall {name}?").format(name=app_name(package)),
                _("Its data on this instance goes with it."), _("Uninstall"), uninstall, danger=True)

    def shortcut_for(self, controller, package=None):
        instance = controller.instance
        name = app_name(package) if package else instance.name
        title = re.sub(r'[\\/:*?"<>|]', "",
                       (_("{name} on {instance}").format(name=name, instance=instance.name) if package
                        else f"{name} (Androidbox)")).strip()
        arguments = ["--instance", instance.id] + (["--launch", package, "--fullscreen"] if package else [])
        desktop = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation))
        text = (_("Opens {name} in Androidbox").format(name=name) if package
                else _("Starts {name} in Androidbox").format(name=instance.name))
        self.run(lambda: system.shortcut(desktop / f"{title}{system.SHORTCUT_SUFFIX}", arguments, text),
                 lambda _result: self.toast(_("Put {title} on your desktop").format(title=title), "good"),
                 lambda error: self.toast(_("Couldn't make the shortcut: {error}").format(error=error), "bad"))

    def find_instance(self, wanted):
        wanted = (wanted or "").lower()
        return next((controller for controller in self.controllers.values()
                     if wanted in (controller.instance.id.lower(), controller.instance.name.lower())), None)

    def handle_request(self, request):
        # A second Androidbox, or a desktop shortcut, asks this one to start an instance or open a game
        quiet = request.get("background")
        if request.get("start_all") or request.get("stop_all"):
            for each in list(self.controllers.values()):
                each.start() if request.get("start_all") else each.stop()
            return
        if request.get("group"):
            self.stop_group(request["group"]) if request.get("stop") else self.start_group(request["group"])
            return
        if isinstance(request.get("create"), dict):
            self.create_from_request(request["create"])
            return
        if not quiet:
            self.bring_back()
        controller = self.find_instance(request.get("instance")) or (self.active() if request.get("launch") else None)
        if request.get("instance") and not controller:
            self.toast(_("There's no instance called {name}").format(name=request["instance"]), "bad")
        if not controller:
            return
        if request.get("launch"):
            controller.launch(request["launch"])
        elif request.get("stop"):
            controller.stop()
        elif request.get("instance") and controller.state in ("off", "crashed"):
            controller.start()
        if not quiet:
            self.select(controller.instance.id)
            if request.get("fullscreen") and not self.isFullScreen():
                self.toggle_fullscreen()

    def create_from_request(self, wanted):
        # From `androidbox create` while the window is open: the window owns the instance list, so it makes it
        try:
            settings = instances.creation_settings(wanted)
        except (TypeError, ValueError) as error:
            self.toast(_("Couldn't create the instance: {error}").format(error=error), "bad")
            return
        group = settings.pop("group", "")
        instance = self.create_instance(settings.pop("name"), select=False, **settings)
        if instance and group:
            self.set_group(self.controllers[instance.id], group)

    def setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(QIcon(str(paths.ICON)), self)
        self.tray.setToolTip("Androidbox")
        self.tray_menu = QMenu()
        self.tray_menu.aboutToShow.connect(self.fill_tray_menu)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(lambda reason: reason in (QSystemTrayIcon.ActivationReason.Trigger,
                                                              QSystemTrayIcon.ActivationReason.DoubleClick)
                                    and self.bring_back())
        self.update_tray()

    def show_android_notification(self, controller, found):
        """An Android notification as a desktop one. Without a tray to show it from, it's a message in the window"""
        title = (_("{app} on {instance}").format(app=found["app"], instance=controller.instance.name)
                 if len(self.controllers) > 1 else found["app"])
        text = "\n".join(part for part in (found["title"], found["text"]) if part)
        if not self.tray:
            self.toast(f"{title}: {text}")
            return
        self.update_tray()
        self.tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.NoIcon, 8000)

    def tray_active(self):
        return bool(self.tray and self.tray.isVisible())

    def update_tray(self):
        if self.tray:
            # The tray icon is also what shows desktop notifications, so it's there while any instance sends them
            notifying = any(c.instance.helper_notifications for c in self.controllers.values())
            self.tray.setVisible(self.prefs["close_to_tray"] or self.background or notifying)

    def fill_tray_menu(self):
        menu = self.tray_menu
        menu.clear()
        menu.addAction(_("Open Androidbox"), self.bring_back)
        menu.addSeparator()
        for controller in self.controllers.values():
            label_text = ((_("Stop {name}") if controller.state not in ("off", "crashed") else _("Start {name}"))
                          .format(name=controller.instance.name))
            menu.addAction(label_text, lambda c=controller: self.toggle_controller(c))
        menu.addSeparator()
        menu.addAction(_("Quit Androidbox"), self.quit_app)

    def toggle_controller(self, controller):
        if controller.state in ("off", "crashed"):
            controller.start()
        else:
            controller.stop()

    def set_relaxed(self, relaxed):
        # Hidden in the tray, the status checks slow right down; coming back catches up at once
        Controller.relaxed = relaxed
        if not relaxed:
            for controller in self.controllers.values():
                controller.nudge()

    def bring_back(self):
        self.set_relaxed(False)
        self.boss_hidden = False
        if self.isMinimized():
            self.showNormal()
        self.show()
        for popout in self.hidden_popouts:
            popout.show()
        self.hidden_popouts = []
        native.raise_window(self.winId())
        self.raise_()
        self.activateWindow()
        if self.pending_update:
            QTimer.singleShot(600, self.offer_update)

    def remember_geometry(self):
        # Full screen is left with F11 and never comes back on its own at the next start
        if self.isVisible() and not self.isFullScreen() and not self.isMinimized():
            self.set_pref("window_geometry", self.saveGeometry().toBase64().data().decode())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() != QEvent.Type.WindowStateChange or not self.isVisible():
            return
        # Minimised is like the tray: nobody is looking, unless a game is still up in its own window
        if self.isMinimized():
            if not any(popout.isVisible() and not popout.isMinimized() for popout in self.popouts.values()):
                self.set_relaxed(True)
        elif Controller.relaxed:
            self.set_relaxed(False)
            self.update_live()

    def unseen(self):
        return not self.isVisible() or self.isMinimized()

    def hide_to_tray(self):
        self.remember_geometry()
        self.hidden_popouts = [popout for popout in self.popouts.values() if popout.isVisible()]
        for popout in self.hidden_popouts:
            popout.hide()
        self.hide()
        self.set_relaxed(True)

    def update_hotkeys(self, announce=False):
        wanted, labels = {}, {}
        if self.prefs["boss_key"]:
            wanted[self.prefs["boss_key"]] = self.boss
            labels[self.prefs["boss_key"]] = _("Androidbox: hide everything (boss key)")
        for macro in macros.load():
            if macro.get("global") and macro.get("hotkey") and macro["hotkey"] not in wanted:
                wanted[macro["hotkey"]] = lambda text=macro["hotkey"]: self.global_macro(text)
                labels[macro["hotkey"]] = _("Androidbox macro: {name}").format(name=macro.get("name") or macro["hotkey"])
        # The answer can take a while on Linux, where the desktop may ask the user first
        self.announce_hotkeys = self.announce_hotkeys or announce
        self.hotkeys.set(wanted, labels)

    def hotkeys_answered(self, refused, why):
        announce, self.announce_hotkeys = self.announce_hotkeys, False
        if not refused or not announce:
            return
        keys = ", ".join(refused)
        if why == UNSUPPORTED:
            self.toast(_("This desktop doesn't let a program listen for shortcuts while another one is in front. "
                         "Adding yourself to the input group makes it possible: sudo usermod -aG input $USER, then "
                         "sign in again"), "bad")
        elif why == DECLINED:
            self.toast(_("The desktop didn't give Androidbox {keys}. You can allow it in the desktop's shortcut "
                         "settings").format(keys=keys), "bad")
        elif native.WINDOWS:
            self.toast(_("Windows won't give Androidbox {keys}. Use Ctrl, Alt, Shift or Win with a key, and one no "
                         "other program has taken").format(keys=keys), "bad")
        else:
            self.toast(_("Androidbox couldn't take {keys}. Use Ctrl, Alt, Shift or Super with a key, and one no other "
                         "program has taken").format(keys=keys), "bad")

    def set_boss_key(self, text):
        self.set_pref("boss_key", text)
        self.update_hotkeys(announce=True)

    def global_macro(self, text):
        focused = QApplication.focusWidget()
        if self.hotkeys.passive and isinstance(focused, PhoneView) and focused.bridge:
            # The key reached the phone in front too, which runs the macro itself
            return
        live = [self.active(), *self.controllers.values()]
        target = next((controller for controller in live if controller and controller.bridge), None)
        if target:
            target.trigger_macro(text)

    def boss(self):
        quiet = not self.boss_hidden
        for controller in self.controllers.values():
            controller.hush(quiet)
        if quiet:
            self.boss_hidden = True
            self.hide_to_tray()
        else:
            self.bring_back()

    def apply_always_on_top(self):
        on = self.prefs["always_on_top"]
        for window in (self, *self.popouts.values()):
            if bool(window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) != on:
                shown = window.isVisible()
                window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
                if shown:
                    window.show()

    def set_start_with_windows(self, enabled):
        try:
            system.start_with_windows(enabled)
        except OSError as error:
            self.toast(_("{name} wouldn't allow that: {error}").format(name=_(system.SIGN_IN_NAME).capitalize(),
                                                                       error=error), "bad")
            return
        self.toast(_("Androidbox will open in the tray when you sign in") if enabled else
                   _("Androidbox no longer starts with {name}").format(name=_(system.SIGN_IN_NAME)))

    def move_files(self):
        if any(controller.state not in ("off", "crashed") for controller in self.controllers.values()):
            self.toast(_("Stop every Android first"), "bad")
            return
        folder = QFileDialog.getExistingDirectory(self, _("Choose where Androidbox keeps its files"),
                                                  str(paths.HOME.parent))
        if not folder:
            return
        target = relocate.target_for(folder)
        confirm(self.dialog_parent(), _("Move Androidbox's files?"),
                _("Everything moves to {target}. That can take a few minutes, and Androidbox restarts when it's done. "
                  "The old copy is deleted after the restart.").format(target=target),
                _("Move"), lambda: self.start_move(folder))

    def start_move(self, folder):
        progress = Progress(self.dialog_parent(), _("Moving files"), _("Copying Android's files to the new place."))

        def moved(target):
            progress.close_modal()
            modal = Modal(self.dialog_parent(), _("Files moved"),
                          _("Androidbox now keeps its files in {target}. It has to restart to use them.").format(
                              target=target), dismissable=False)
            modal.action(_("Restart Androidbox"), self.restart)
            modal.open()

        self.run(lambda: relocate.move(folder, self.byte_progress(progress)), moved,
                 lambda error: progress.done(_("Couldn't move the files"), str(error)))

    def restart(self):
        # Once only: a second helper would start a second copy of Androidbox
        if self.closing:
            return
        system.restart()
        self.quit_app()


    def toggle_fullscreen(self):
        chrome = (self.sidebar, self.header, self.screen.tools)
        if self.isFullScreen():
            for part in chrome:
                part.show()
            self.screen.set_edge_to_edge(False)
            if self.was_maximized:
                self.showMaximized()
            else:
                self.showNormal()
            return
        if not self.active():
            return
        self.show_page("screen")
        self.was_maximized = self.isMaximized()
        for part in chrome:
            part.hide()
        self.screen.set_edge_to_edge(True)
        self.showFullScreen()
        self.toast(_("Press F11 to leave full screen"))

    def closeEvent(self, event):
        event.ignore()
        if self.prefs["close_to_tray"] and self.tray_active() and not self.closing:
            self.hide_to_tray()
            if not self.told_about_tray:
                self.told_about_tray = True
                self.tray.showMessage(_("Androidbox is still running"),
                                      _("Open it again from the tray icon. Quit from there to shut Android down."),
                                      QSystemTrayIcon.MessageIcon.Information, 5000)
            return
        self.quit_app()

    def quit_app(self, patience=90, progress=None):
        if self.closing:
            return
        self.closing = True
        self.remember_geometry()
        # A watchdog thread, not a Qt timer: it still fires if the UI thread or the event loop is stuck
        watchdog = threading.Timer(patience + 5, os._exit, (0,))
        watchdog.daemon = True
        watchdog.start()
        self.hotkeys.set({})
        self.remote.stop()
        if self.tray:
            self.tray.hide()
        for popout in list(self.popouts.values()):
            popout.close()
        running = [c for c in self.controllers.values() if c.state not in ("off", "crashed")]
        if not running:
            QApplication.quit()
            return
        if not progress:
            self.hide()
        remaining = [len(running)]

        def stopped():
            remaining[0] -= 1
            if remaining[0] == 0:
                QApplication.quit()

        for controller in running:
            controller.stop(then=stopped)
        QTimer.singleShot(patience * 1000, QApplication.quit)
