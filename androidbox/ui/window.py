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

from .. import (VERSION, browser, claude, diagnostics, emulator, gamelist, installer, instances, keymap, macros,
                mirror, native, paths, profiles, relocate, settings, system, updates)
from ..hotkeys import DECLINED, UNSUPPORTED, Hotkeys
from . import tasks
from .controller import Controller, plural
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
                      Offer, ToolButton, button, column, confirm, divider, glyph_css, label, retheme, row, style_title_bar)

PAGES = {
    "screen": ("screen", "Screen"),
    "controls": ("game", "Game controls"),
    "macros": ("macro", "Macros"),
    "library": ("library", "Apps"),
    "settings": ("settings", "Settings"),
    "instances": ("apps", "All instances"),
    "profile": ("person", "Profile"),
    "gamelist": ("game", "Game list"),
}

GLOBAL_PAGES = ("instances", "profile", "gamelist")
# The header detail (a package name, say) is cut down to fit, but never below this or past the longer one
HEADER_DETAIL_WIDTHS = (120, 240)

UPDATE_CHECK_HOURS = 6


def update_permission():
    if native.WINDOWS:
        return "Windows may ask for permission first."
    install = system.linux_install()
    # Installed under /usr, the update runs as root through pkexec
    return "Your password is asked for first, because it's installed for every user." \
        if install and install[0] == "system" else ""


STATES = {"on": "Running", "booting": "Starting…", "stopping": "Shutting down…", "crashed": "Stopped unexpectedly"}
BACKUP_FILTER = "Androidbox backup (*.androidbox)"
LAYOUT_FILTER = "Game controls (*.json)"
PROFILE_FILTER = f"Androidbox profile (*{profiles.EXTENSION})"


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
        self.sidebar.setFixedWidth(264)
        layout = QVBoxLayout(self.sidebar)
        layout.setContentsMargins(14, 0, 14, 14)
        layout.setSpacing(6)

        logo = label()
        logo.setPixmap(QIcon(str(paths.ICON)).pixmap(26, 26))
        brand = row(logo, label("Androidbox", "Brand"), None, spacing=10, margins=(4, 0, 0, 0))
        brand.setFixedHeight(68)
        brand.mousePressEvent = lambda event: self.logo_clicked()
        layout.addWidget(brand)

        add = ToolButton(ICONS["add"], "Create an instance", self.new_instance)
        add.setFixedSize(28, 28)
        layout.addWidget(row(label("Instances", "Section"), None, add, margins=(4, 4, 0, 2)))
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
        self.overview = NavButton(ICONS["apps"], "All instances")
        self.overview.clicked.connect(lambda: self.select(None))
        layout.addWidget(self.overview)
        self.game_list_nav = NavButton(ICONS["game"], "Game list")
        self.game_list_nav.clicked.connect(lambda: self.show_page("gamelist"))
        self.game_list_nav.setVisible(self.prefs["game_list"])
        layout.addWidget(self.game_list_nav)
        layout.addStretch(1)

        layout.addWidget(button("Search everything  ·  Ctrl+K", self.open_palette, kind="secondary"))
        self.status = label("", "Small")
        self.status.setContentsMargins(4, 6, 0, 4)
        self.power = button("Start Android", self.toggle_power)
        self.power_area = column(self.status, self.power, spacing=0)
        layout.addWidget(self.power_area)
        work = button("Find my work", lambda: QDesktopServices.openUrl(QUrl("https://wolklaw.dev")), kind="quiet")
        work.setToolTip("Opens wolklaw.dev")
        thank = button("Thank the dev", lambda: QDesktopServices.openUrl(QUrl("https://paypal.me/Wolklaw")),
                       kind="quiet")
        thank.setToolTip("Opens PayPal")
        layout.addWidget(row(None, work, thank, None, margins=(0, 4, 0, 0)))
        return self.sidebar

    def build_header(self):
        self.header = QFrame()
        self.header.setObjectName("Header")
        self.header_text = ("", "")
        # The header's width, not the window's, decides what fits in it
        self.header.installEventFilter(self)
        self.header.setFixedHeight(68)
        layout = QHBoxLayout(self.header)
        layout.setContentsMargins(28, 0, 24, 0)
        layout.setSpacing(24)
        self.header_title = label("", "HeaderTitle")
        self.header_detail = label("", "Small")
        layout.addWidget(column(self.header_title, self.header_detail, spacing=0))
        # The pages of an instance are tabs up here, so the sidebar is only about which instance
        self.tabs = QWidget()
        tabs_layout = QHBoxLayout(self.tabs)
        tabs_layout.setContentsMargins(0, 0, 0, 0)
        tabs_layout.setSpacing(6)
        self.nav_buttons = {}
        for name in ("screen", "controls", "macros", "library", "settings"):
            tab = TabButton(PAGES[name][1])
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
        self.profile_chip.setToolTip("Your profile: game controls, macros, presets and preferences")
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
        modal = Modal(self.dialog_parent(), "Something went wrong", details.strip().splitlines()[-1])
        modal.action("OK")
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
            self.toast(f"Androidbox updated to {VERSION}. What's new is on the GitHub releases page", "good")
        if self.prefs["seen_version"] != VERSION:
            self.set_pref("seen_version", VERSION)
        if paths.MIGRATED:
            self.toast("Welcome back to Androidbox. Your instances and settings were moved over from DroidCore", "good")
        if profiles.sync_missing():
            self.toast("Your sync folder isn't available. Using this PC's copy of your profiles for now", "bad")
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

        menu.addAction("Start" if off else "Stop", lambda: self.toggle_controller(controller)).setEnabled(not busy)
        menu.addAction("Open in its own window", lambda: self.pop_out(controller))
        menu.addAction("Settings", lambda: opened("settings"))
        if not instance.real:
            menu.addAction("Clone", lambda: self.clone_instance(controller)).setEnabled(off)
            menu.addAction("Back up…", lambda: self.back_up(controller)).setEnabled(off)
        menu.addSeparator()
        menu.addAction("Remove" if instance.real else "Delete…", lambda: self.delete_instance(controller))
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
        self.status.setText(f"<span style='color:{color}'>●</span>&nbsp; {STATES.get(state, 'Off')} · "
                            f"{controller.instance.android}")
        off = state in ("off", "crashed")
        self.power.setText("Start Android" if off else "Stop Android")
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
            title = PAGES[self.page][1]
            running = sum(1 for c in self.controllers.values() if c.state == "on")
            detail = f"{running} of {len(self.controllers)} running" if self.page == "instances" else ""
        else:
            title = controller.instance.name
            detail = controller.package if self.page == "screen" and controller.on and controller.package else \
                f"{controller.instance.android}  ·  {STATE_WORDS.get(controller.state, 'Off')}"
        self.header_text = (title, detail)
        self.header_title.setToolTip(title)
        self.header_detail.setToolTip(detail)
        self.update_stats()

    def update_stats(self):
        controller = self.active()
        usage = controller.usage if controller and controller.on else None
        if usage:
            self.header_stats.setText(f"{usage[0]:.0f}% CPU  ·  {usage[1]:.1f} GB")
        self.header_stats.setProperty("wanted", bool(usage))
        self.fit_header()

    def fit_header(self):
        """Gives the title, the detail and the CPU chip only the room the tabs and the profile leave them. A long
        package name, a long instance name or a wider font (Linux has no Segoe UI) must never squeeze the tabs."""
        layout = self.header.layout()
        gap = layout.spacing()
        margins = layout.contentsMargins()
        room = self.header.width() - margins.left() - margins.right() - gap
        shortest, longest = HEADER_DETAIL_WIDTHS
        if not self.tabs.isHidden():
            tabs = self.nav_buttons.values()
            spare = room - self.profile_chip.full_width() - shortest
            for tab in tabs:
                tab.set_tight(False)
            needed = self.tabs.sizeHint().width() + gap
            for tab in tabs:
                tab.set_tight(spare < needed)
            self.tabs.layout().invalidate()
            room -= self.tabs.sizeHint().width() + gap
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
            self.toast("Start Android first")
            return
        progress = Progress(self.dialog_parent(), "Ad-free browser",
                            "Getting Firefox from Mozilla, then opening uBlock Origin in it.")
        last = [0.0]

        def report(stage, done, total):
            now = time.monotonic()
            if stage == "download" and now - last[0] < 0.1 and done < total:
                return
            last[0] = now
            if stage == "download":
                text, fraction = f"Downloading Firefox · {done / 1e6:,.0f} of {total / 1e6:,.0f} MB", done / total
            else:
                text, fraction = "Installing Firefox…", 1.0
            self.later(lambda: progress.update_progress(text, fraction))

        def finished(_):
            progress.done("One more tap", "Firefox is now your browser and it's open on uBlock Origin. Tap "
                          "Add to Firefox, then Add. After that, ads are blocked on every website, YouTube included.")
            if controller is self.active():
                self.show_page("screen")

        self.run(lambda: browser.set_up(controller.emulator, report), finished,
                 lambda error: progress.done("Couldn't set up Firefox", str(error)))

    def check_for_updates(self, manual=False):
        if not (manual or self.prefs["check_updates"]):
            return

        def found(release):
            if not updates.newer(release.version):
                if manual:
                    self.toast(f"Androidbox {VERSION} is the newest version", "good")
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
                self.toast("Couldn't reach GitHub. Check your internet connection", "bad")

        self.run(updates.latest, found, failed)

    def notes_for(self, release):
        return f"\n\nWhat's new:\n{release.notes}" if release.notes else ""

    def offer_download_page(self, release):
        # A copy run from source, or a release without a checksum, is downloaded by hand
        modal = Modal(self.dialog_parent(), f"Androidbox {release.version} is out",
                      f"You have {VERSION}. The new version is on GitHub, ready to download.{self.notes_for(release)}")
        modal.action("Skip this version", lambda: self.set_pref("skipped_version", release.version), kind="secondary")
        modal.action("Download", lambda: QDesktopServices.openUrl(QUrl(release.page)))
        modal.open()

    def offer_flatpak_update(self, release):
        # Only Flatpak can replace this copy, and its repository may get a release some time after GitHub does
        command = f"flatpak update {system.FLATPAK_ID}"
        modal = Modal(self.dialog_parent(), f"Androidbox {release.version} is out",
                      f"You have {VERSION}. This copy updates through Flatpak: use your software center, or run "
                      f"{command} in a terminal. If nothing is offered yet, the Flatpak hasn't caught up with "
                      f"GitHub.{self.notes_for(release)}")
        modal.action("Skip this version", lambda: self.set_pref("skipped_version", release.version), kind="secondary")
        modal.action("Copy command", lambda: QApplication.clipboard().setText(command))
        modal.open()

    def offer_update_download(self, release):
        modal = Modal(self.dialog_parent(), f"Androidbox {release.version} is out",
                      f"You have {VERSION}. Androidbox can download the new version now, check it against GitHub's "
                      f"checksum, and then ask before restarting to install it.{self.notes_for(release)}")
        modal.action("Skip this version", lambda: self.set_pref("skipped_version", release.version), kind="secondary")
        modal.action("Download", lambda: self.fetch_update(release, quiet=False))
        modal.open()

    def fetch_update(self, release, quiet):
        progress = None if quiet else Progress(self.dialog_parent(), f"Androidbox {release.version}",
                                               "Downloading the update from GitHub.")
        last = [0.0]

        def report(done, total):
            now = time.monotonic()
            if progress and (now - last[0] >= 0.1 or done >= total):
                last[0] = now
                self.later(lambda: progress.update_progress(f"{done / 1e6:,.0f} of {total / 1e6:,.0f} MB",
                                                            done / max(total, 1)))

        def fetched(file):
            if progress:
                progress.close_modal()
            self.pending_update = (release, file)
            self.offer_update(manual=not quiet)

        def failed(error):
            if progress:
                progress.done("The update didn't download", f"{error}. Try again later, or get it from GitHub.")

        self.run(lambda: updates.download(release, report), fetched, failed)

    def offer_update(self, manual=False):
        # Offered once a session, and only where it will be seen: a copy hidden in the tray shows a notice instead
        release, file = self.pending_update
        if self.offered_update == release.version and not manual:
            return
        if not self.isVisible():
            if self.tray_active() and self.offered_update != release.version:
                self.offered_update = release.version
                self.tray.showMessage(f"Androidbox {release.version} is ready", "Open Androidbox to install it.",
                                      QSystemTrayIcon.MessageIcon.Information, 8000)
            return
        self.offered_update = release.version
        modal = Modal(self.dialog_parent(), f"Androidbox {release.version} is ready",
                      "Androidbox saves your Androids, installs the update and opens again. "
                      f"{update_permission()}{self.notes_for(release)}")
        modal.action("Later", kind="secondary")
        modal.action("Restart and update", self.install_update)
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
        progress = Progress(self.dialog_parent(), f"Updating to Androidbox {release.version}",
                            "Saving your Androids, then installing. Androidbox opens again by itself.")
        progress.update_progress("Saving your Androids…", 1.0)
        try:
            system.install_update(file)
        except (OSError, ValueError) as error:
            self.pending_update = None
            progress.done("The update couldn't start", f"{error}. Get it from GitHub instead.")
            return
        self.quit_app(patience=25, progress=progress)

    def export_controls(self, package):
        file, _ = QFileDialog.getSaveFileName(self, "Export game controls", self.folder_for("controls", f"{package}.json"),
                                              LAYOUT_FILTER)
        if file:
            self.remember_folder("controls", file)
            keymap.export(package, file)
            self.toast(f"Saved the layout to {Path(file).name}", "good")

    def import_controls(self, package):
        file, _ = QFileDialog.getOpenFileName(self, "Import game controls", self.folder_for("controls"),
                                              LAYOUT_FILTER)
        if not file:
            return
        self.remember_folder("controls", file)
        try:
            count = keymap.import_layout(package, file)
        except (OSError, ValueError, TypeError, KeyError):
            self.toast("That file isn't a game controls layout", "bad")
            return
        for phone in [self.screen.phone, *(popout.screen.phone for popout in self.popouts.values())]:
            if phone.package == package:
                phone.load_controls()
        self.controls_changed()
        self.toast(f"Imported {count} controls for {package}", "good")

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
            modal = Modal(self.dialog_parent(), f"Download {instance.android}",
                          f"{instance.name} runs {instance.android}, which isn't on this PC yet. It's a {size:.1f} GB "
                          "download from Google, and you only need it once.")
            terms = "\n\n".join(licenses.values())
            modal.add(button("Read the license", lambda: show_text(self.dialog_parent(), "License", terms),
                             kind="link"))
            modal.cancel()
            modal.action("Agree and download", lambda: self.download_image(controller, packages))
            modal.open()

        self.run(lambda: installer.resolve(instance.api, tools=False), resolved,
                 lambda _: self.toast("Couldn't reach Google. Check your internet connection", "bad"))

    def redownload_image(self, controller):
        instance = controller.instance
        same_image = [other for other in self.controllers.values() if other.instance.api == instance.api]
        running = [other for other in same_image if other.state not in ("off", "crashed")]
        if running:
            names = ", ".join(other.instance.name for other in running)
            self.toast(f"Stop {names} first: they share this Android image", "bad")
            return

        def resolved(result):
            packages, _ = result
            confirm(self.dialog_parent(), f"Redownload {instance.android}?",
                   f"Gets the current version of {instance.android} straight from Google again, replacing the "
                   "copy on this PC. Worth trying if Android reports it isn't Play Protect certified, or "
                   "otherwise seems broken: Google occasionally fixes problems like that in a newer image.",
                   "Redownload", lambda: self.download_image(controller, packages, force=True))

        self.run(lambda: installer.resolve(instance.api, tools=False), resolved,
                 lambda _: self.toast("Couldn't reach Google. Check your internet connection", "bad"))

    def download_image(self, controller, packages, force=False):
        name = controller.instance.android
        subtitle = "Straight from Google again." if force else "Straight from Google. This happens once."
        progress = Progress(self.dialog_parent(), f"Getting {name}", subtitle)
        last = [0.0]

        def report(package, done, total, stage):
            now = time.monotonic()
            if now - last[0] < 0.1 and done < total:
                return
            last[0] = now
            verb = {"download": "Downloading", "verify": "Verifying", "unpack": "Unpacking"}[stage]
            amount = f" · {done / 1e6:,.0f} of {total / 1e6:,.0f} MB" if stage == "download" else ""
            self.later(lambda: progress.update_progress(f"{verb} {name}{amount}", done / max(total, 1)))

        def installed(_):
            progress.close_modal()
            controller.start()

        self.run(lambda: installer.install(packages, report, force), installed,
                 lambda error: progress.done("Download stopped", f"{error}. Start the instance again to resume."))

    def back_up(self, controller):
        if controller.instance.real:
            self.toast("That's for Androidbox's own instances, not a connected phone")
            return
        instance = controller.instance
        if controller.state not in ("off", "crashed"):
            self.toast(f"Stop {instance.name} before backing it up")
            return
        file, _ = QFileDialog.getSaveFileName(self, "Back up instance",
                                              self.folder_for("backups", f"{instance.name} backup.androidbox"),
                                              BACKUP_FILTER)
        if not file:
            return
        self.remember_folder("backups", file)
        progress = Progress(self.dialog_parent(), "Backing up", f"Saving {instance.name} to {Path(file).name}.")
        self.run(lambda: instances.backup(instance, file, self.byte_progress(progress)),
                 lambda _: progress.done("Backup saved", f"{instance.name} is saved in {file}. Restore it any time "
                                                         "from All instances."),
                 lambda error: progress.done("Backup failed", str(error)))

    def restore_backup(self):
        file, _ = QFileDialog.getOpenFileName(self, "Restore a backup", self.folder_for("backups"), BACKUP_FILTER)
        if not file:
            return
        self.remember_folder("backups", file)
        try:
            slot = instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        progress = Progress(self.dialog_parent(), "Restoring", f"Unpacking {Path(file).name}.")

        def restored(instance):
            if any(existing.name == instance.name for existing in self.instances):
                instance.name = f"{instance.name} (restored)"
            instances.adopt(self.instances, instance)
            self.add_controller(instance)
            progress.done("Restored", f"{instance.name} is back, with its apps and data.")
            self.select(instance.id)

        self.run(lambda: instances.restore(file, slot, self.byte_progress(progress)), restored,
                 lambda error: progress.done("Restore failed", str(error)))

    def byte_progress(self, progress):
        last = [0.0]

        def report(done, total):
            now = time.monotonic()
            if now - last[0] >= 0.1 or done >= total:
                last[0] = now
                self.later(lambda: progress.update_progress(f"{done / 1e9:.1f} of {total / 1e9:.1f} GB",
                                                            done / total))

        return report

    def new_instance(self):
        try:
            instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        modal = Modal(self.dialog_parent(), "New instance",
                      "A separate Android with its own apps, accounts and settings.")
        name = QLineEdit(f"Android {len(self.instances) + 1}")
        name.setMaxLength(32)
        display = QComboBox()
        for preset, (width, height, _) in instances.RESOLUTIONS.items():
            display.addItem(f"{preset}  ·  {width}×{height}", preset)
        android = QComboBox()
        android.addItem("Android 16 (recommended)", "36")
        android.addItem("Android 11 (runs older 32-bit games)", "30")
        android.addItem("Android 4.1 — for OUYA/GameStick games (experimental, slow, no Play Store)",
                        installer.LEGACY_API)
        storage = QComboBox()
        for size in instances.DISK_SIZES:
            storage.addItem(f"{size} GB" + ("  (big games need more)" if size == instances.DISK_SIZES[0] else ""), size)
        location, location_row = self.storage_location_picker(self.prefs["default_storage_path"])
        modal.add(label("Name", "Section"))
        modal.add(name)
        saved = profiles.presets()
        start = QComboBox()
        start.addItem("Standard settings", None)
        for values in saved:
            start.addItem(values["name"], values)
        custom = [label("Display", "Section"), display, label("Android version", "Section"), android,
                  label("Storage", "Section"), storage, label("Keep its files in", "Section"), location_row]
        if saved:
            modal.add(label("Start from", "Section"))
            modal.add(start)

            def pick():
                for widget in custom:
                    widget.setVisible(start.currentData() is None)

            start.currentIndexChanged.connect(pick)
        for widget in custom:
            modal.add(widget)
        modal.cancel()
        modal.action("Create", lambda: self.create_instance(name.text(), display.currentData(), android.currentData(),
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
        modal = Modal(self.dialog_parent(), "Connect your phone",
                      "Shows your phone's screen here and lets you use it with your mouse, keyboard, keymaps, "
                      "gamepad and macros. Turn on USB debugging in the phone's Developer options, plug it in, "
                      "and allow this PC when the phone asks.", width=480)
        found = QComboBox()
        status = label("Looking for phones…", "Small", wrap=True)
        known = {instance.device for instance in self.instances if instance.real}

        def look():
            found.clear()
            status.setText("Looking for phones…")

            def listed(phones):
                found.clear()
                for serial, state, name in phones:
                    if serial in known:
                        continue
                    note = {"device": "", "unauthorized": "  (allow this PC on the phone, then look again)",
                            "offline": "  (offline, unplug it and plug it back in)"}.get(state, f"  ({state})")
                    found.addItem(f"{name}  ·  {serial}{note}", (serial, state, name))
                status.setText("" if found.count() else "No phone found yet. Check the cable and that USB "
                                                        "debugging is on, or connect over Wi-Fi below.")

            self.run(mirror.devices, listed, lambda _: status.setText("adb couldn't list phones"))

        modal.add(label("Over USB", "Section"))
        modal.add(row(found, button("Look again", look, kind="secondary")))
        modal.add(status)
        modal.add(label("Over Wi-Fi", "Section"))
        modal.add(label("On the phone, open Developer options, then Wireless debugging. Type the address it shows. "
                        "The first time, tap Pair device with pairing code and type that address and code too.",
                        "Small", wrap=True))
        address = QLineEdit()
        address.setPlaceholderText("Address, like 192.168.1.20:41235")
        pairing = QLineEdit()
        pairing.setPlaceholderText("Pairing address (first time only)")
        code = QLineEdit()
        code.setPlaceholderText("Code")
        code.setMaxLength(6)
        code.setFixedWidth(90)
        modal.add(address)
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
                wifi_status.setText("Also type the address from the main Wireless debugging screen in the top box. "
                                    "Its port isn't the pairing one.")
                wifi_status.show()
                return False
            if not wifi and not found.currentData():
                status.setText("Pick a phone, or type its Wi-Fi address")
                return False
            if not wifi and found.currentData()[1] != "device":
                status.setText("The phone hasn't allowed this PC yet. Tap Allow on the phone, then look again.")
                return False
            adding.append(True)
            status.setText("Connecting…")

            def work():
                if wifi:
                    if pairing.text().strip() and code.text().strip():
                        ok, message = mirror.pair(pairing.text(), code.text())
                        if not ok:
                            raise OSError(f"Pairing didn't work: {message}")
                    ok, message = mirror.connect(wifi)
                    if not ok:
                        raise OSError(f"Couldn't connect: {message}")
                    serial = wifi if ":" in wifi else f"{wifi}:5555"
                    name = next((name for found_serial, _, name in mirror.devices() if found_serial == serial),
                                "Phone")
                else:
                    serial, _, name = found.currentData()
                size = mirror.screen_size(serial)
                if not size:
                    raise OSError("The phone didn't say its screen size. Unlock it and try again.")
                return serial, name, size

            def done(result):
                adding.clear()
                serial, name, (width, height, density) = result
                modal.close_modal()
                instance = instances.create(self.instances, name, device=serial, width=width, height=height,
                                            density=density, block_ads=False)
                self.add_controller(instance)
                self.select(instance.id)
                self.toast(f"Added {instance.name}. Start it to see its screen.", "good")

            def failed(error):
                adding.clear()
                status.setText("")
                (wifi_status if wifi else status).setText(str(error))
                if wifi:
                    wifi_status.show()

            wifi_status.hide()
            self.run(work, done, failed)
            return False

        modal.action("Add phone", add)
        modal.open()
        look()

    def choose_default_storage(self):
        folder = QFileDialog.getExistingDirectory(self, "Default location for new instances",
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
        field.setPlaceholderText("The default location" if default_path else "The same folder as Androidbox itself")

        def browse():
            folder = QFileDialog.getExistingDirectory(self, "Keep this instance's files in", field.text() or
                                                       default_path or str(Path.home()))
            if folder:
                field.setText(folder)

        choose = button("Choose…", browse, kind="secondary")
        default = button("Default", lambda: field.setText(default_path), kind="secondary")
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
        self.toast(f"Created {instance.name}. Its first start takes a little longer.", "good")
        return instance

    def clone_instance(self, controller):
        if controller.instance.real:
            self.toast("That's for Androidbox's own instances, not a connected phone")
            return
        if controller.state not in ("off", "crashed"):
            self.toast(f"Stop {controller.instance.name} before cloning it")
            return
        try:
            slot = instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        self.toast(f"Cloning {controller.instance.name}…")

        def cloned(copy):
            instances.adopt(self.instances, copy)
            self.add_controller(copy)
            self.pages["instances"].refresh()
            self.toast(f"Created {copy.name}", "good")

        def failed(error):
            reason = "the disk is full" if getattr(error, "errno", None) == 28 else str(error)
            self.toast(f"Couldn't clone {controller.instance.name}: {reason}", "bad")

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

            def erased(_=None):
                self.deleting.discard(instance.id)
                if not instance.real and instance.folder.exists():
                    # Usually another program still has a file open. The instance is gone from the list either way
                    self.toast(f"Deleted {instance.name}, but some of its files are still in {instance.folder}. "
                               "Delete that folder yourself once nothing is using it", "bad")
                    return
                self.toast(f"{'Removed' if instance.real else 'Deleted'} {instance.name}", "good")

            popout = self.popouts.get(instance.id)
            if popout:
                popout.close()
            self.toast(f"{'Removing' if instance.real else 'Deleting'} {instance.name}…")
            controller.stop(then=stopped)

        if instance.real:
            confirm(self.dialog_parent(), f"Remove {instance.name}?", "Androidbox stops showing this phone and "
                    "takes it off the list. Nothing on the phone is touched.", "Remove", delete, danger=True)
            return
        confirm(self.dialog_parent(), f"Delete {instance.name}?", "This removes the instance with all of its apps "
                "and data. This can't be undone.", "Delete", delete, danger=True)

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
                item.set_live(controller.thumb, f"{usage[0]:.0f}%  ·  {usage[1]:.1f} GB" if usage else "")
        self.update_stats()
        if self.page == "instances":
            self.pages["instances"].update_live()

    def logo_clicked(self):
        now = time.monotonic()
        self.logo_taps = [tap for tap in self.logo_taps if now - tap < 4] + [now]
        if len(self.logo_taps) >= fun.LOGO_CLICKS:
            self.logo_taps = []
            self.toast(random.choice(fun.LOGO_QUIPS))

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
        self.toast(fun.SECRETS.get(phrase, ""))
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
                add(f"Go to {PAGES[name][1]}", "Page", lambda name=name: self.show_page(name))
        add("Go to All instances", "Page", lambda: self.select(None))
        add("Go to Profile", "Page", lambda: self.show_page("profile"))
        add("Remote play", "Setting", lambda: show_link(self) if self.remote.running else self.select(None))
        if self.prefs["game_list"]:
            add("Go to Game list", "Page", lambda: self.show_page("gamelist"))
        for other in self.controllers.values():
            name = other.instance.name
            add(f"Open {name}", "Instance", lambda other=other: self.select(other.instance.id))
            if other.state in ("off", "crashed"):
                add(f"Start {name}", "Instance", other.start)
            elif other.state == "on":
                add(f"Stop {name}", "Instance", other.stop)
                add(f"Restart {name}", "Instance", other.restart)
        for title, method, needs_live in (
                ("Take a screenshot", "screenshot", True), ("Record the screen", "toggle_video", True),
                ("Rotate the screen", "rotate", True), ("Full screen", "toggle_fullscreen", False),
                ("Open in its own window", "toggle_popout", False), ("Install apps", "choose_apps", False),
                ("Add files to Downloads", "choose_files", False), ("Save files from Android", "pull_files", True),
                ("Set location", "choose_location", True), ("Shake the device", "shake", True),
                ("Game controls on or off", "toggle_game_controls", False),
                ("Edit game controls", "edit_controls", False), ("Record a macro", "record_macro", True),
                ("Eco mode on or off", "toggle_eco", False), ("Mute on or off", "toggle_mute", False),
                ("Sync input on or off", "toggle_sync", False), ("Keep Androidbox on top", "toggle_pin", False),
                ("Show or hide the inspector", "toggle_inspector", False)):
            if live or not needs_live:
                add(title, "Action", getattr(self, method))
        if controller:
            page = self.pages["settings"]
            page.refresh(controller)
            for title in page.titles():
                add(title, "Setting", lambda title=title: (self.show_page("settings"), page.search(title)))
            if live:
                for state in controller.emulator.snapshots():
                    add(f"Load the saved state {state}", "Saved state",
                        lambda state=state: self.load_snapshot(controller, state))
                for macro in macros.load():
                    add(f"Play the macro {macro['name']}", "Macro",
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
            for kind, at, action, message in (("start", instance.start_at, controller.start, "Started"),
                                              ("stop", instance.stop_at, controller.stop, "Stopped")):
                if at == clock and self.scheduled.get((instance.id, kind)) != stamp:
                    self.scheduled[(instance.id, kind)] = stamp
                    action()
                    self.toast(f"{message} {instance.name} on schedule")

    def set_automation(self, controller, **changes):
        for key, value in changes.items():
            setattr(controller.instance, key, value)
        controller.save()

    def set_time(self, controller, key, text):
        text = text.strip()
        found = re.fullmatch(r"([01]?\d|2[0-3])[:.]([0-5]\d)", text)
        if text and not found:
            self.toast("Use a time like 08:30, in 24-hour form", "bad")
            self.refresh_settings()
            self.refresh_tools()
            return
        self.set_automation(controller, **{key: f"{int(found[1]):02d}:{found[2]}" if found else ""})
        self.refresh_settings()
        self.refresh_tools()

    def save_snapshot(self, controller):
        if not controller.on:
            self.toast("Start Android first", "bad")
            return

        def submit(text):
            name = emulator.snapshot_name(text)
            if name in controller.emulator.snapshots():
                self.toast(f"There is already a state called {name}. Delete it first", "bad")
                return False
            self.toast(f"Saving {name}…")
            self.run(lambda: controller.emulator.save_snapshot(name),
                     lambda ok: self.snapshot_done(ok, f"Saved the state {name}", "Couldn't save the state"))

        self.ask("Save the current state", "Keeps this instance exactly as it is now: its apps, its data and what's "
                                           "on screen. Load it later to come back to this moment.",
                 "Before the next level", "Save", submit)

    def snapshot_done(self, ok, success, failure):
        self.toast(success if ok else failure, "good" if ok else "bad")
        self.refresh_settings()
        # Saved states are also listed in the side panel beside the screen
        self.refresh_tools()

    def load_snapshot(self, controller, name):
        if not name or not controller.on:
            self.toast("Start Android first", "bad")
            return

        def load():
            self.toast(f"Loading {name}…")
            self.run(lambda: controller.emulator.load_snapshot(name),
                     lambda ok: self.snapshot_done(ok, f"Back to {name}", "Couldn't load that state"))

        confirm(self.dialog_parent(), f"Go back to {name}?", "Everything done in this instance since it was saved "
                "is lost, unless you save the current state first.", "Load it", load)

    def delete_snapshot(self, controller, name):
        if not name:
            return

        def remove():
            if controller.on:
                return controller.emulator.delete_snapshot(name)
            # With Android off there is no console to ask, and a saved state is just a folder
            shutil.rmtree(controller.instance.folder / "snapshots" / name, ignore_errors=True)
            return True

        confirm(self.dialog_parent(), f"Delete {name}?", "The saved state is removed for good.", "Delete",
                lambda: self.run(remove, lambda ok: self.snapshot_done(ok, f"Deleted {name}",
                                                                       "Couldn't delete that state")), danger=True)

    def collect_diagnostics(self, controller):
        instance = controller.instance
        file, _ = QFileDialog.getSaveFileName(self, "Save diagnostics",
                                              self.folder_for("diagnostics", f"{instance.name} diagnostics.zip"),
                                              "Zip files (*.zip)")
        if not file:
            return
        self.remember_folder("diagnostics", file)
        self.toast("Collecting diagnostics…")

        def done(problems):
            self.toast(f"Saved {Path(file).name}. " + (f"Found {plural(problems, 'known problem')}: open "
                       "summary.txt first" if problems else "No known problems in the log"), "good")

        self.run(lambda: diagnostics.collect(controller.emulator, file), done,
                 lambda error: self.toast(f"Couldn't save diagnostics: {error}", "bad"))

    def set_hardware(self, controller, **changes):
        # A text box reports "finished" whenever it loses focus, changed or not
        if all(getattr(controller.instance, key) == value for key, value in changes.items()):
            return
        for key, value in changes.items():
            setattr(controller.instance, key, value)
        controller.save()
        if controller.state in ("on", "booting"):
            self.toast("Saved. Restart Android to use it")

    def test_proxy(self, text):
        self.toast("Testing the proxy…")
        self.run(lambda: instances.test_proxy(text),
                 lambda result: self.toast(result[1], "good" if result[0] else "bad"),
                 lambda error: self.toast(f"Couldn't test the proxy: {error}", "bad"))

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
        modal = Modal(self.dialog_parent(), "Custom display",
                      "Any size from 320 to 3840 pixels. Density is how large things look: 160 is small, 420 is a "
                      "phone and 640 is huge.")
        fields = {key: QLineEdit(str(getattr(instance, key))) for key in instances.SIZE_LIMITS}
        modal.add(label("Width and height, in pixels", "Section"))
        modal.add(row(fields["width"], fields["height"]))
        modal.add(label("Density, in dpi", "Section"))
        modal.add(fields["density"])

        def apply():
            try:
                values = {key: int(field.text()) for key, field in fields.items()}
            except ValueError:
                self.toast("Use whole numbers", "bad")
                return False
            for key, (low, high) in instances.SIZE_LIMITS.items():
                if not low <= values[key] <= high:
                    self.toast(f"{key.capitalize()} has to be between {low} and {high}", "bad")
                    return False
            self.set_hardware(controller, **values)

        modal.cancel()
        modal.action("Use this display", apply)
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
                self.toast(f"{instance.name} gets {size} GB the next time it starts")

        modal = confirm(self.dialog_parent(), "Change storage?", f"{instance.name} gets {size} GB, which erases every "
                        "app and all data on it. This can't be undone.", "Erase and change", erase, danger=True)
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
        modal = Modal(self.dialog_parent(), "Download mirrors",
                      "Other places to get Android from when Google's servers are slow or blocked, one web address "
                      "per line. They're tried in order after Google. Downloads are still checked against the "
                      "checksums in the package list, whichever source they came from. Example: "
                      "https://mirrors.cloud.tencent.com/AndroidSDK/")
        field = QPlainTextEdit("\n".join(self.prefs["mirrors"]))
        field.setPlaceholderText("https://mirrors.cloud.tencent.com/AndroidSDK/")
        field.setMinimumHeight(110)
        modal.add(field)
        modal.cancel()

        def save():
            lines = [line.strip() for line in field.toPlainText().splitlines() if line.strip()]
            valid = [mirror for mirror in map(installer.normalize_mirror, lines) if mirror]
            if len(valid) < len(lines):
                self.toast("Skipped lines that aren't web addresses starting with http:// or https://", "bad")
            self.set_pref("mirrors", valid)
            self.toast(f"Using {len(valid)} mirror{'s' if len(valid) != 1 else ''} after Google" if valid
                       else "Downloading from Google only", "good")
            if then:
                then()

        modal.action("Save", save)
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
        menu.addAction("Manage profiles…", lambda: self.show_page("profile"))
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
            self.toast("Your profile was updated from another PC")

    def switch_profile(self, name):
        if name == profiles.active():
            return
        profiles.activate(name)
        self.reload_profile()
        self.toast(f"Switched to {name}", "good")

    def new_profile(self):
        def submit(text):
            try:
                name = profiles.create(text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.switch_profile(name)

        self.ask("New profile", "Start fresh with your own game controls, macros and presets.", "", "Create", submit)

    def rename_profile(self, name):
        def submit(text):
            try:
                profiles.rename(name, text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.reload_profile()

        self.ask("Rename profile", f"A new name for {name}.", name, "Rename", submit)

    def duplicate_profile(self, name):
        def submit(text):
            try:
                profiles.duplicate(name, text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.pages["profile"].refresh()
            self.toast(f"Created {text.strip()}", "good")

        self.ask("Duplicate profile", f"Copy {name} with all of its layouts, macros and presets.",
                 profiles.unique(f"{name} copy"), "Duplicate", submit)

    def delete_profile(self, name):
        if len(profiles.names()) < 2:
            self.toast("Keep at least one profile", "bad")
            return
        layouts, saved, presets = profiles.summary(name)
        note = " It is deleted on every PC that syncs it." if profiles.syncing() else ""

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
            self.toast(f"Deleted {name}", "good")

        confirm(self.dialog_parent(), f"Delete {name}?", f"This removes its {layouts} game layouts, {saved} macros "
                f"and {presets} presets. This can't be undone.{note}", "Delete", delete, danger=True)

    def export_profile(self, name):
        file, _ = QFileDialog.getSaveFileName(self, "Export profile", self.folder_for("profiles", f"{name}{profiles.EXTENSION}"),
                                              PROFILE_FILTER)
        if file:
            self.remember_folder("profiles", file)
            profiles.export(name, file)
            self.toast(f"Saved {name} to {Path(file).name}", "good")

    def import_profile(self):
        file, _ = QFileDialog.getOpenFileName(self, "Import a profile", self.folder_for("profiles"), PROFILE_FILTER)
        if not file:
            return
        self.remember_folder("profiles", file)
        try:
            name = profiles.import_profile(file)
        except (OSError, ValueError) as error:
            self.toast(str(error), "bad")
            return
        self.pages["profile"].refresh()
        self.toast(f"Imported {name}. Switch to it whenever you like", "good")

    def choose_sync_folder(self):
        start = profiles.sync_folder() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Choose a sync folder", start)
        if not folder or Path(folder) == Path(profiles.sync_folder() or "."):
            return
        try:
            uploaded, found = profiles.start_sync(folder)
        except OSError as error:
            self.toast(f"Couldn't use that folder: {error}", "bad")
            return
        self.reload_profile()
        parts = []
        if uploaded:
            parts.append(f"added {plural(uploaded, 'profile')} from this PC")
        if found:
            parts.append(f"found {plural(found, 'profile')} already there")
        self.toast(f"Syncing through {Path(folder).name}" + (f": {', '.join(parts)}" if parts else ""), "good")

    def stop_syncing(self):
        try:
            profiles.stop_sync()
        except OSError as error:
            self.toast(f"Couldn't copy your profiles back: {error}", "bad")
            return
        self.reload_profile()
        self.toast("Sync is off. This PC keeps its own copy of your profiles", "good")

    def save_preset(self, controller):
        instance = controller.instance

        def submit(text):
            try:
                name = profiles.save_preset(text, instance)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.toast(f"Saved the preset {name} to {profiles.active()}", "good")

        self.ask("Save as a preset", "Name it, and it shows up when you create an instance.", instance.name, "Save",
                 submit)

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
                skipped.append(f"{controller.instance.name} ({reason})")
            else:
                controller.play_macro(macro)
                playing.append(controller)
        if not playing:
            self.toast(f"{macro['name']} didn't play: " + ", ".join(skipped), "bad")
            return
        text = f"Playing {macro['name']} on {plural(len(playing), 'instance')} in {group}"
        self.toast(text + (". Skipped " + ", ".join(skipped) if skipped else ""), "text" if skipped else "good")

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
            self.toast(f"Started from the {name} layout. Move each control onto the game's button", "good")

        if keymap.load(package):
            confirm(self.dialog_parent(), "Replace this game's controls?",
                    f"The {name} layout takes the place of the controls you set up for {package}.", "Replace", apply,
                    danger=True)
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
        parts = [part for part, there in (("a frame rate", listed.get("fps")), ("controls", listed.get("controls")))
                 if there]
        self.offer.show_offer(f"The game list has {' and '.join(parts)} for {listed['name']}. Use them?",
                              "Use them", lambda: self.use_game_setup(controller, package))

    def open_link(self, url):
        QDesktopServices.openUrl(QUrl(url))

    def open_in_play(self, controller, package):
        def opened(result):
            code, output = result
            if code != 0:
                self.toast(f"Google Play didn't open: {output.splitlines()[-1] if output else 'no answer'}", "bad")
                return
            self.select(controller.instance.id)

        self.run(lambda: controller.emulator.open_url(gamelist.play_link(package)), opened,
                 lambda error: self.toast(f"Google Play didn't open: {error}", "bad"))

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
            self.toast(f"Created {instance.name} with {' and '.join(less)}, as much as this PC can spare", "good")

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
            self.toast(f"Using the game list's {' and '.join(changed)} for {listed['name']}", "good")

        if listed.get("controls") and keymap.load(package):
            confirm(self.dialog_parent(), "Replace this game's controls?",
                    f"The game list's layout takes the place of the controls you set up for {listed['name']}. "
                    "Export yours first on the Controls page if you want to keep them.", "Replace", apply, danger=True)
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
            self.offer.show_offer(f"The game list doesn't say how {name} runs on {gamelist.android_name(api)} yet. "
                                  "Add what you saw?", "Draft it",
                                  lambda: self.share_to_game_list(api, package, name, record))

        self.run(look, noted, lambda _: None)

    def share_to_game_list(self, api, package, name, record=None):
        modal = Modal(self.dialog_parent(), "Share to the game list",
                      "Makes an entry with how this game runs here, its frame rate and its controls, for the game "
                      "list on GitHub. Only share what you have checked yourself."
                      + (" Androidbox filled in what it saw while you played; change anything that's wrong."
                         if record else ""), width=520)
        title = QLineEdit(name)
        title.setMaxLength(gamelist.NAME_LIMIT)
        works = QComboBox()
        for value, words in gamelist.WORKS.items():
            works.addItem(words, value)
        notes = QLineEdit(gamelist.guess_notes(record) if record else "")
        notes.setMaxLength(gamelist.NOTES_LIMIT)
        notes.setPlaceholderText("Anything worth knowing: a setting to change, what doesn't work")
        if record:
            works.setCurrentIndex(works.findData(gamelist.guess_works(record)))
        # The instance it ran on can go in as a suggestion, when that is the one on this Android version
        here = self.active()
        suggestion = gamelist.suggestion_from(here.instance) if here and not here.instance.real \
            and here.instance.api == api else None
        suggest = QComboBox()
        suggest.addItem("Don't suggest an instance", None)
        if suggestion:
            words = gamelist.instance_summary({"instance": suggestion})
            suggest.addItem(f"Suggest {here.instance.name}'s setup: {words}", suggestion)
        modal.add(label("Name", "Section"))
        modal.add(title)
        modal.add(label(f"How it runs on {gamelist.android_name(api)}", "Section"))
        modal.add(works)
        modal.add(label("Notes", "Section"))
        modal.add(notes)
        if suggestion:
            modal.add(label("Instance", "Section"))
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
            self.toast("GitHub opened with the entry filled in. Commit it there to open the pull request", "good")

        def save():
            entry = made()
            if not entry:
                return False
            file, _ = QFileDialog.getSaveFileName(self, "Save the game list entry",
                                                  self.folder_for("game_list", f"{package}.json"), LAYOUT_FILTER)
            if not file:
                return False
            self.remember_folder("game_list", file)
            Path(file).write_text(json.dumps(entry, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            finished()
            done = Modal(self.dialog_parent(), "Saved",
                         f"{Path(file).name} is ready. Add it to the games folder on GitHub in a pull request, or "
                         "upload it there with Add file, and it shows up for everyone once it is merged.")
            done.cancel("Close")
            done.action("Open the games folder", lambda: self.open_link(gamelist.CONTRIBUTE))
            done.open()

        modal.action("Save file…", save, kind="secondary")
        modal.action("Send on GitHub", send)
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
            self.toast(f"Stopped {app_name(package)}" if ok else f"Couldn't stop {app_name(package)}",
                       "good" if ok else "bad")

        self.run(lambda: controller.emulator.force_stop(package), finished)

    def pick_apps(self, controller):
        files, _ = QFileDialog.getOpenFileNames(self, "Install apps", self.folder_for("apps"),
                                                "Android apps (*.apk *.apkm *.xapk *.apks);;All files (*)")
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
            self.toast(f"Stopped {count} app{'s' if count != 1 else ''}", "good")

        self.run(stop, finished)

    def clear_app_data(self, controller, package):
        def clear():
            def finished(ok):
                controller.running.discard(package)
                self.toast(f"Cleared {app_name(package)}'s data" if ok else f"Couldn't clear {app_name(package)}",
                           "good" if ok else "bad")

            self.run(lambda: controller.emulator.clear_data(package), finished)

        confirm(self.dialog_parent(), f"Clear {app_name(package)}'s data?",
                "Its saved games, settings and sign-ins on this instance are erased. The app stays installed.",
                "Clear data", clear, danger=True)

    def uninstall_app(self, controller, package):
        def uninstall():
            def finished(ok):
                controller.apps = None
                if self.page == "library":
                    self.show_page("library")
                text = f"Removed {app_name(package)}" if ok else f"Couldn't remove {package}"
                self.toast(text, "good" if ok else "bad")

            self.run(lambda: controller.emulator.uninstall(package), finished)

        confirm(self.dialog_parent(), f"Uninstall {app_name(package)}?", "Its data on this instance goes with it.",
                "Uninstall", uninstall, danger=True)

    def shortcut_for(self, controller, package=None):
        instance = controller.instance
        name = app_name(package) if package else instance.name
        title = re.sub(r'[\\/:*?"<>|]', "", f"{name} on {instance.name}" if package else f"{name} (Androidbox)").strip()
        arguments = ["--instance", instance.id] + (["--launch", package, "--fullscreen"] if package else [])
        desktop = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation))
        text = f"Opens {name} in Androidbox" if package else f"Starts {instance.name} in Androidbox"
        self.run(lambda: system.shortcut(desktop / f"{title}{system.SHORTCUT_SUFFIX}", arguments, text),
                 lambda _: self.toast(f"Put {title} on your desktop", "good"),
                 lambda error: self.toast(f"Couldn't make the shortcut: {error}", "bad"))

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
            self.toast(f"There's no instance called {request['instance']}", "bad")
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
            self.toast(f"Couldn't create the instance: {error}", "bad")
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
        where = f" on {controller.instance.name}" if len(self.controllers) > 1 else ""
        title = found["app"] + where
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
        menu.addAction("Open Androidbox", self.bring_back)
        menu.addSeparator()
        for controller in self.controllers.values():
            verb = "Stop" if controller.state not in ("off", "crashed") else "Start"
            menu.addAction(f"{verb} {controller.instance.name}", lambda c=controller: self.toggle_controller(c))
        menu.addSeparator()
        menu.addAction("Quit Androidbox", self.quit_app)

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
            labels[self.prefs["boss_key"]] = "Androidbox: hide everything (boss key)"
        for macro in macros.load():
            if macro.get("global") and macro.get("hotkey") and macro["hotkey"] not in wanted:
                wanted[macro["hotkey"]] = lambda text=macro["hotkey"]: self.global_macro(text)
                labels[macro["hotkey"]] = f"Androidbox macro: {macro.get('name') or macro['hotkey']}"
        # The answer can take a while on Linux, where the desktop may ask the user first
        self.announce_hotkeys = self.announce_hotkeys or announce
        self.hotkeys.set(wanted, labels)

    def hotkeys_answered(self, refused, why):
        announce, self.announce_hotkeys = self.announce_hotkeys, False
        if not refused or not announce:
            return
        keys = ", ".join(refused)
        if why == UNSUPPORTED:
            self.toast("This desktop doesn't let a program listen for shortcuts while another one is in front. Adding "
                       "yourself to the input group makes it possible: sudo usermod -aG input $USER, then sign in "
                       "again", "bad")
        elif why == DECLINED:
            self.toast(f"The desktop didn't give Androidbox {keys}. You can allow it in the desktop's shortcut "
                       "settings", "bad")
        elif native.WINDOWS:
            self.toast(f"Windows won't give Androidbox {keys}. Use Ctrl, Alt, Shift or Win with a key, and one no "
                       "other program has taken", "bad")
        else:
            self.toast(f"Androidbox couldn't take {keys}. Use Ctrl, Alt, Shift or Super with a key, and one no other "
                       "program has taken", "bad")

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
            self.toast(f"{system.SIGN_IN_NAME.capitalize()} wouldn't allow that: {error}", "bad")
            return
        self.toast("Androidbox will open in the tray when you sign in" if enabled else "Androidbox no longer starts "
                   f"with {system.SIGN_IN_NAME}")

    def move_files(self):
        if any(controller.state not in ("off", "crashed") for controller in self.controllers.values()):
            self.toast("Stop every Android first", "bad")
            return
        folder = QFileDialog.getExistingDirectory(self, "Choose where Androidbox keeps its files",
                                                  str(paths.HOME.parent))
        if not folder:
            return
        target = relocate.target_for(folder)
        confirm(self.dialog_parent(), "Move Androidbox's files?",
                f"Everything moves to {target}. That can take a few minutes, and Androidbox restarts when it's done. "
                "The old copy is deleted after the restart.", "Move", lambda: self.start_move(folder))

    def start_move(self, folder):
        progress = Progress(self.dialog_parent(), "Moving files", "Copying Android's files to the new place.")

        def moved(target):
            progress.close_modal()
            modal = Modal(self.dialog_parent(), "Files moved", f"Androidbox now keeps its files in {target}. It has "
                          "to restart to use them.", dismissable=False)
            modal.action("Restart Androidbox", self.restart)
            modal.open()

        self.run(lambda: relocate.move(folder, self.byte_progress(progress)), moved,
                 lambda error: progress.done("Couldn't move the files", str(error)))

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
        self.toast("Press F11 to leave full screen")

    def closeEvent(self, event):
        event.ignore()
        if self.prefs["close_to_tray"] and self.tray_active() and not self.closing:
            self.hide_to_tray()
            if not self.told_about_tray:
                self.told_about_tray = True
                self.tray.showMessage("Androidbox is still running", "Open it again from the tray icon. Quit from "
                                      "there to shut Android down.", QSystemTrayIcon.MessageIcon.Information, 5000)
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
