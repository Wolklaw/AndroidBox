import json
import random
import re
import os
import shutil
import threading
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QRect, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLineEdit, QMainWindow,
                               QMenu, QPlainTextEdit, QScrollArea, QStackedWidget, QSystemTrayIcon, QVBoxLayout,
                               QWidget)

from .. import i18n
from . import localization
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
from . import theme
from .theme import COLORS, ICONS, Fonts, stylesheet
from .widgets import (STATE_WORDS, STATUS_COLORS, InstanceButton, Modal, NavButton, ProfileButton, TabButton, Toast,
                      Offer, ToolButton, button, column, confirm, divider, glyph_css, label, retheme, row, style_title_bar)

PAGES = {
    "screen": ("screen", i18n.t("Screen")),
    "controls": ("game", i18n.t("Game controls")),
    "macros": ("macro", i18n.t("Macros")),
    "library": ("library", i18n.t("Apps")),
    "settings": ("settings", i18n.t("Settings")),
    "instances": ("apps", i18n.t("All instances")),
    "profile": ("person", i18n.t("Profile")),
    "gamelist": ("game", i18n.t("Game list")),
}

GLOBAL_PAGES = ("instances", "profile", "gamelist")
# The header detail (a package name, say) is cut down to fit, but never below this or past the longer one
HEADER_DETAIL_WIDTHS = (120, 240)

DISPLAY_NAMES = {"width": i18n.t("Width"), "height": i18n.t("Height"), "density": i18n.t("Density")}

UPDATE_CHECK_HOURS = 6


def update_permission():
    if native.WINDOWS:
        return i18n.t("Windows may ask for permission first.")
    install = system.linux_install()
    # Installed under /usr, the update runs as root through pkexec
    return i18n.t("Your password is asked for first, because it's installed for every user.") \
        if install and install[0] == "system" else ""


STATES = {"on": i18n.t("Running"), "booting": i18n.t("Starting…"), "stopping": i18n.t("Shutting down…"), "crashed": i18n.t("Stopped unexpectedly")}
BACKUP_FILTER = i18n.t("Androidbox backup (*.androidbox)")
LAYOUT_FILTER = i18n.t("Game controls (*.json)")
PROFILE_FILTER = i18n.t('Androidbox profile (*{EXTENSION})').format(EXTENSION=profiles.EXTENSION)


def documents():
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation))


class MainWindow(QMainWindow, ScreenActions):
    def __init__(self, background=False, request=None):
        super().__init__()
        localization.set_text(self, "Androidbox", 'setWindowTitle')
        self.setWindowIcon(QIcon(str(paths.ICON)))
        self.resize(1280, 840)
        self.setMinimumSize(980, 660)
        profiles.start()
        self.prefs = settings.load()
        installer.set_mirrors(self.prefs["mirrors"])
        if self.prefs["claude_access"]:
            claude.enable()
        self.instances = instances.load()
        self.controllers = {}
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

        add = ToolButton(ICONS["add"], i18n.t("Create an instance"), self.new_instance)
        add.setFixedSize(28, 28)
        layout.addWidget(row(label(i18n.t("Instances"), "Section"), None, add, margins=(4, 4, 0, 2)))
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
        self.overview = NavButton(ICONS["apps"], i18n.t("All instances"))
        self.overview.clicked.connect(lambda: self.select(None))
        layout.addWidget(self.overview)
        self.game_list_nav = NavButton(ICONS["game"], i18n.t("Game list"))
        self.game_list_nav.clicked.connect(lambda: self.show_page("gamelist"))
        self.game_list_nav.setVisible(self.prefs["game_list"])
        layout.addWidget(self.game_list_nav)
        layout.addStretch(1)

        layout.addWidget(button(i18n.t("Search everything  ·  Ctrl+K"), self.open_palette, kind="secondary"))
        self.status = label("", "Small")
        self.status.setContentsMargins(4, 6, 0, 4)
        self.power = button(i18n.t("Start Android"), self.toggle_power)
        self.power_area = column(self.status, self.power, spacing=0)
        layout.addWidget(self.power_area)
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
            tab = TabButton(i18n.p("page tab", "Game controls") if name == "controls" else PAGES[name][1])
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
        localization.set_text(self.profile_chip, i18n.t("Your profile: game controls, macros, presets and preferences"), 'setToolTip')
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
        modal = Modal(self.dialog_parent(), i18n.t("Something went wrong"), details.strip().splitlines()[-1])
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
            self.toast(i18n.t("Androidbox updated to {VERSION}. What's new is on the GitHub releases page").format(VERSION=VERSION), "good")
        if self.prefs["seen_version"] != VERSION:
            self.set_pref("seen_version", VERSION)
        if paths.MIGRATED:
            self.toast(i18n.t("Welcome back to Androidbox. Your instances and settings were moved over from DroidCore"), "good")
        if profiles.sync_missing():
            self.toast(i18n.t("Your sync folder isn't available. Using this PC's copy of your profiles for now"), "bad")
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
        item = InstanceButton(instance)
        item.clicked.connect(lambda: self.select(instance.id))
        item.power_clicked.connect(lambda: self.toggle_controller(controller))
        self.instance_buttons[instance.id] = item
        self.instance_list.addWidget(item)
        self.fit_instance_list()
        return controller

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
        localization.set_text(self.status, f"<span style='color:{color}'>●</span>&nbsp; {STATES.get(state, i18n.t('Off'))} · "
                            f"{controller.instance.android}")
        off = state in ("off", "crashed")
        localization.set_text(self.power, i18n.t("Start Android") if off else i18n.t("Stop Android"))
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
        if name in GLOBAL_PAGES:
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
            detail = i18n.t("{running} of {total} running").format(running=running, total=len(self.controllers)) if self.page == "instances" else ""
        else:
            title = controller.instance.name
            detail = controller.package if self.page == "screen" and controller.on and controller.package else \
                f"{controller.instance.android}  ·  {STATE_WORDS.get(controller.state, i18n.t('Off'))}"
        self.header_text = (title, detail)
        localization.set_text(self.header_title, title, 'setToolTip')
        localization.set_text(self.header_detail, detail, 'setToolTip')
        self.update_stats()

    def update_stats(self):
        controller = self.active()
        usage = controller.usage if controller and controller.on else None
        if usage:
            localization.set_text(self.header_stats, i18n.t('{value:.0f}% CPU  ·  {value2:.1f} GB').format(value=usage[0], value2=usage[1]))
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
        title, detail = (i18n.render(text) for text in self.header_text)
        detail_width = self.header_detail.fontMetrics().horizontalAdvance(detail)
        title_width = self.header_title.fontMetrics().horizontalAdvance(title)
        wanted = max(title_width, min(detail_width, longest))
        chip = self.header_stats.sizeHint().width() + gap
        # The sidebar card already shows the CPU and memory, so the header chip is the first thing to go
        stats = bool(self.header_stats.property("wanted")) and room - chip >= wanted
        self.header_stats.setVisible(stats)
        if stats:
            room -= chip
        # Long translated tabs may need the space normally reserved for header details.
        room = max(room, 40)
        localization.set_text(self.header_title, self.header_title.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, room))
        localization.set_text(self.header_detail, self.header_detail.fontMetrics().elidedText(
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
            self.pages["instances"].refresh()
            self.update_header()
        if controller is self.active():
            self.update_power()
            self.update_header()
            if self.page in ("screen", "settings", "macros", "controls", "library"):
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
        if controller is self.active():
            if self.page == "macros":
                self.pages["macros"].refresh(controller)
            self.refresh_tools()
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
        if key == "always_on_top":
            self.apply_always_on_top()
        self.refresh_tools()
        self.screen.phone.update()
        for popout in self.popouts.values():
            popout.refresh_tools()
            popout.screen.phone.update()

    def set_language(self, name):
        if name == self.prefs["language"] or self.closing:
            return
        self.prefs["language"] = name
        settings.save(self.prefs, "language")
        # Do not rebuild pages: they may contain an unsaved name, proxy or macro edit.
        localization.use(name)
        self.apply_language()

    def apply_language(self):
        localization.refresh()
        for widget in QApplication.allWidgets():
            if hasattr(widget, "search_words"):
                title, text = widget.search_words
                widget.setProperty("search", f"{title} {text}".lower())
                widget.setProperty("title", i18n.render(title))
            if isinstance(widget, Palette):
                widget.narrow(widget.field.text())
            widget.update()
        self.update_power()
        self.update_header()
        self.refresh_tools()
        for popout in self.popouts.values():
            popout.refresh_tools()
        for page in self.pages.values():
            if isinstance(page, SettingsPage) and hasattr(page, "box"):
                page.filter(page.box.text())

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
            self.toast(i18n.t("Start Android first"))
            return
        progress = Progress(self.dialog_parent(), i18n.t("Ad-free browser"),
                            i18n.t("Getting Firefox from Mozilla, then opening uBlock Origin in it."))
        last = [0.0]

        def report(stage, done, total):
            now = time.monotonic()
            if stage == "download" and now - last[0] < 0.1 and done < total:
                return
            last[0] = now
            if stage == "download":
                text, fraction = i18n.t('Downloading Firefox · {value:,.0f} of {value2:,.0f} MB').format(
                        value=done / 1e6,
                        value2=total / 1e6), done / total
            else:
                text, fraction = i18n.t("Installing Firefox…"), 1.0
            self.later(lambda: progress.update_progress(text, fraction))

        def finished(_):
            progress.done(i18n.t("One more tap"), i18n.t("Firefox is now your browser and it's open on uBlock Origin. Tap "
                          "Add to Firefox, then Add. After that, ads are blocked on every website, YouTube included."))
            if controller is self.active():
                self.show_page("screen")

        self.run(lambda: browser.set_up(controller.emulator, report), finished,
                 lambda error: progress.done(i18n.t("Couldn't set up Firefox"), str(error)))

    def check_for_updates(self, manual=False):
        if not (manual or self.prefs["check_updates"]):
            return

        def found(release):
            if not updates.newer(release.version):
                if manual:
                    self.toast(i18n.t('Androidbox {VERSION} is the newest version').format(VERSION=VERSION), "good")
                return
            if not manual and self.prefs["skipped_version"] == release.version:
                return
            if self.pending_update and self.pending_update[0].version == release.version:
                return self.offer_update(manual)
            if not (release.installable and system.can_update()):
                self.offer_download_page(release)
            elif self.prefs["auto_update"]:
                self.fetch_update(release, quiet=not manual)
            else:
                self.offer_update_download(release)

        def failed(error):
            if manual:
                self.toast(i18n.t("Couldn't reach GitHub. Check your internet connection"), "bad")

        self.run(updates.latest, found, failed)

    def notes_for(self, release):
        return i18n.t("\n\nWhat's new:\n{notes}").format(notes=release.notes) if release.notes else ""

    def offer_download_page(self, release):
        # A copy run from source, or a release without a checksum, is downloaded by hand
        modal = Modal(self.dialog_parent(), i18n.t('Androidbox {version} is out').format(version=release.version),
                      i18n.t('You have {VERSION}. The new version is on GitHub, ready to download.{value}').format(
                              VERSION=VERSION,
                              value=self.notes_for(release)))
        modal.action(i18n.t("Skip this version"), lambda: self.set_pref("skipped_version", release.version), kind="secondary")
        modal.action(i18n.t("Download"), lambda: QDesktopServices.openUrl(QUrl(release.page)))
        modal.open()

    def offer_update_download(self, release):
        modal = Modal(self.dialog_parent(), i18n.t('Androidbox {version} is out').format(version=release.version),
                      i18n.t(
                              'You have {VERSION}. Androidbox can download the new version now, check it against '
                              "GitHub's checksum, and then ask before restarting to install it.{value}").format(
                              VERSION=VERSION,
                              value=self.notes_for(release)))
        modal.action(i18n.t("Skip this version"), lambda: self.set_pref("skipped_version", release.version), kind="secondary")
        modal.action(i18n.t("Download"), lambda: self.fetch_update(release, quiet=False))
        modal.open()

    def fetch_update(self, release, quiet):
        progress = None if quiet else Progress(self.dialog_parent(), i18n.t('Androidbox {version}').format(version=release.version),
                                               i18n.t("Downloading the update from GitHub."))
        last = [0.0]

        def report(done, total):
            now = time.monotonic()
            if progress and (now - last[0] >= 0.1 or done >= total):
                last[0] = now
                self.later(lambda: progress.update_progress(i18n.t("{done:,.0f} of {total:,.0f} MB").format(done=done / 1e6, total=total / 1e6),
                                                            done / max(total, 1)))

        def fetched(file):
            if progress:
                progress.close_modal()
            self.pending_update = (release, file)
            self.offer_update(manual=not quiet)

        def failed(error):
            if progress:
                progress.done(i18n.t("The update didn't download"), i18n.t('{error}. Try again later, or get it from GitHub.').format(error=error))

        self.run(lambda: updates.download(release, report), fetched, failed)

    def offer_update(self, manual=False):
        # Offered once a session, and only where it will be seen: a copy hidden in the tray shows a notice instead
        release, file = self.pending_update
        if self.offered_update == release.version and not manual:
            return
        if not self.isVisible():
            if self.tray_active() and self.offered_update != release.version:
                self.offered_update = release.version
                self.tray.showMessage(i18n.t('Androidbox {version} is ready').format(version=release.version), i18n.t("Open Androidbox to install it."),
                                      QSystemTrayIcon.MessageIcon.Information, 8000)
            return
        self.offered_update = release.version
        modal = Modal(self.dialog_parent(), i18n.t('Androidbox {version} is ready').format(version=release.version),
                      i18n.t(
                              'Androidbox saves your Androids, installs the update and opens again. '
                              '{value}{value2}').format(
                              value=update_permission(),
                              value2=self.notes_for(release)))
        modal.action(i18n.t("Later"), kind="secondary")
        modal.action(i18n.t("Restart and update"), self.install_update)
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
        progress = Progress(self.dialog_parent(), i18n.t('Updating to Androidbox {version}').format(version=release.version),
                            i18n.t("Saving your Androids, then installing. Androidbox opens again by itself."))
        progress.update_progress(i18n.t("Saving your Androids…"), 1.0)
        try:
            system.install_update(file)
        except (OSError, ValueError) as error:
            self.pending_update = None
            progress.done(i18n.t("The update couldn't start"), i18n.t('{error}. Get it from GitHub instead.').format(error=error))
            return
        self.quit_app(patience=25, progress=progress)

    def export_controls(self, package):
        file, _ = localization.file_dialog(QFileDialog.getSaveFileName, self, i18n.t("Export game controls"), str(documents() / f"{package}.json"),
                                              LAYOUT_FILTER)
        if file:
            keymap.export(package, file)
            self.toast(i18n.t('Saved the layout to {name}').format(name=Path(file).name), "good")

    def import_controls(self, package):
        file, _ = localization.file_dialog(QFileDialog.getOpenFileName, self, i18n.t("Import game controls"), str(documents()), LAYOUT_FILTER)
        if not file:
            return
        try:
            count = keymap.import_layout(package, file)
        except (OSError, ValueError, TypeError, KeyError):
            self.toast(i18n.t("That file isn't a game controls layout"), "bad")
            return
        for phone in [self.screen.phone, *(popout.screen.phone for popout in self.popouts.values())]:
            if phone.package == package:
                phone.load_controls()
        self.controls_changed()
        self.toast(i18n.n("Imported {count} control for {package}", "Imported {count} controls for {package}", count).format(
                count=count,
                package=package), "good")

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
            modal = Modal(self.dialog_parent(), i18n.t('Download {android}').format(android=i18n.t(instance.android)),
                          i18n.t(
                                  "{name} runs {android}, which isn't on this PC yet. It's a {size:.1f} GB "
                                  'download from Google, and you only need it once.').format(
                                  name=instance.name,
                                  android=i18n.t(instance.android),
                                  size=size))
            terms = "\n\n".join(licenses.values())
            modal.add(button(i18n.t("Read the license"), lambda: show_text(self.dialog_parent(), i18n.t("License"), terms),
                             kind="link"))
            modal.cancel()
            modal.action(i18n.t("Agree and download"), lambda: self.download_image(controller, packages))
            modal.open()

        self.run(lambda: installer.resolve(instance.api, tools=False), resolved,
                 lambda _: self.toast(i18n.t("Couldn't reach Google. Check your internet connection"), "bad"))

    def redownload_image(self, controller):
        instance = controller.instance
        same_image = [other for other in self.controllers.values() if other.instance.api == instance.api]
        running = [other for other in same_image if other.state not in ("off", "crashed")]
        if running:
            names = ", ".join(other.instance.name for other in running)
            self.toast(i18n.t('Stop {names} first: they share this Android image').format(names=names), "bad")
            return

        def resolved(result):
            packages, _ = result
            confirm(self.dialog_parent(), i18n.t('Redownload {android}?').format(android=i18n.t(instance.android)),
                   i18n.t(
                           'Gets the current version of {android} straight from Google again, replacing the copy '
                           "on this PC. Worth trying if Android reports it isn't Play Protect certified, or "
                           'otherwise seems broken: Google occasionally fixes problems like that in a newer '
                           'image.').format(android=i18n.t(instance.android)),
                   i18n.t("Redownload"), lambda: self.download_image(controller, packages, force=True))

        self.run(lambda: installer.resolve(instance.api, tools=False), resolved,
                 lambda _: self.toast(i18n.t("Couldn't reach Google. Check your internet connection"), "bad"))

    def download_image(self, controller, packages, force=False):
        name = controller.instance.android
        subtitle = i18n.t("Straight from Google again.") if force else i18n.t("Straight from Google. This happens once.")
        progress = Progress(self.dialog_parent(), i18n.t('Getting {name}').format(name=name), subtitle)
        last = [0.0]

        def report(package, done, total, stage):
            now = time.monotonic()
            if now - last[0] < 0.1 and done < total:
                return
            last[0] = now
            verb = {"download": i18n.t("Downloading"), "verify": i18n.t("Verifying"), "unpack": i18n.t("Unpacking")}[stage]
            amount = i18n.t(" · {done:,.0f} of {total:,.0f} MB").format(done=done / 1e6, total=total / 1e6) if stage == "download" else ""
            self.later(lambda: progress.update_progress(i18n.t("{verb} {name}{amount}").format(verb=verb, name=i18n.t(name), amount=amount), done / max(total, 1)))

        def installed(_):
            progress.close_modal()
            controller.start()

        self.run(lambda: installer.install(packages, report, force), installed,
                 lambda error: progress.done(i18n.t("Download stopped"), i18n.t('{error}. Start the instance again to resume.').format(error=error)))

    def back_up(self, controller):
        if controller.instance.real:
            self.toast(i18n.t("That's for Androidbox's own instances, not a connected phone"))
            return
        instance = controller.instance
        if controller.state not in ("off", "crashed"):
            self.toast(i18n.t('Stop {name} before backing it up').format(name=instance.name))
            return
        file, _ = localization.file_dialog(QFileDialog.getSaveFileName, self, i18n.t("Back up instance"),
                                              str(documents() / f"{instance.name} backup.androidbox"), BACKUP_FILTER)
        if not file:
            return
        progress = Progress(self.dialog_parent(), i18n.t("Backing up"), i18n.t('Saving {name} to {name2}.').format(name=instance.name, name2=Path(file).name))
        self.run(lambda: instances.backup(instance, file, self.byte_progress(progress)),
                 lambda _: progress.done(i18n.t("Backup saved"), i18n.t('{name} is saved in {file}. Restore it any time from All instances.').format(
                         name=instance.name,
                         file=file)),
                 lambda error: progress.done(i18n.t("Backup failed"), str(error)))

    def restore_backup(self):
        file, _ = localization.file_dialog(QFileDialog.getOpenFileName, self, i18n.t("Restore a backup"), str(documents()), BACKUP_FILTER)
        if not file:
            return
        try:
            slot = instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        progress = Progress(self.dialog_parent(), i18n.t("Restoring"), i18n.t('Unpacking {name}.').format(name=Path(file).name))

        def restored(instance):
            if any(existing.name == instance.name for existing in self.instances):
                instance.name = f"{instance.name} (restored)"
            instances.adopt(self.instances, instance)
            self.add_controller(instance)
            progress.done(i18n.t("Restored"), i18n.t('{name} is back, with its apps and data.').format(name=instance.name))
            self.select(instance.id)

        self.run(lambda: instances.restore(file, slot, self.byte_progress(progress)), restored,
                 lambda error: progress.done(i18n.t("Restore failed"), str(error)))

    def byte_progress(self, progress):
        last = [0.0]

        def report(done, total):
            now = time.monotonic()
            if now - last[0] >= 0.1 or done >= total:
                last[0] = now
                self.later(lambda: progress.update_progress(i18n.t("{done:.1f} of {total:.1f} GB").format(done=done / 1e9, total=total / 1e9),
                                                            done / total))

        return report

    def new_instance(self):
        try:
            instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        modal = Modal(self.dialog_parent(), i18n.t("New instance"),
                      i18n.t("A separate Android with its own apps, accounts and settings."))
        name = QLineEdit(f"Android {len(self.instances) + 1}")
        name.setMaxLength(32)
        display = QComboBox()
        for preset, (width, height, _) in instances.RESOLUTIONS.items():
            localization.add_item(display, i18n.t("{preset}  ·  {width}×{height}").format(
                preset=i18n.t(preset), width=width, height=height), preset)
        android = QComboBox()
        localization.add_item(android, i18n.t("Android 16 (recommended)"), "36")
        localization.add_item(android, i18n.t("Android 11 (runs older 32-bit games)"), "30")
        localization.add_item(android, i18n.t("Android 4.1 — for OUYA/GameStick games (experimental, slow, no Play Store)"), installer.LEGACY_API)
        storage = QComboBox()
        for size in instances.DISK_SIZES:
            localization.add_item(storage, i18n.t("{size} GB").format(size=size) + (i18n.t("  (big games need more)") if size == instances.DISK_SIZES[0] else ""), size)
        location, location_row = self.storage_location_picker(self.prefs["default_storage_path"])
        modal.add(label(i18n.t("Name"), "Section"))
        modal.add(name)
        saved = profiles.presets()
        start = QComboBox()
        localization.add_item(start, i18n.t("Standard settings"), None)
        for values in saved:
            localization.add_item(start, values["name"], values)
        custom = [label(i18n.t("Display"), "Section"), display, label(i18n.t("Android version"), "Section"), android,
                  label(i18n.t("Storage"), "Section"), storage, label(i18n.t("Keep its files in"), "Section"), location_row]
        if saved:
            modal.add(label(i18n.t("Start from"), "Section"))
            modal.add(start)

            def pick():
                for widget in custom:
                    widget.setVisible(start.currentData() is None)

            start.currentIndexChanged.connect(pick)
        for widget in custom:
            modal.add(widget)
        modal.cancel()
        modal.action(i18n.t("Create"), lambda: self.create_instance(name.text(), display.currentData(), android.currentData(),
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
        modal = Modal(self.dialog_parent(), i18n.t("Connect your phone"),
                      i18n.t("Shows your phone's screen here and lets you use it with your mouse, keyboard, keymaps, "
                      "gamepad and macros. Turn on USB debugging in the phone's Developer options, plug it in, "
                      "and allow this PC when the phone asks."), width=480)
        found = QComboBox()
        status = label(i18n.t("Looking for phones…"), "Small", wrap=True)
        known = {instance.device for instance in self.instances if instance.real}

        def look():
            found.clear()
            localization.set_text(status, i18n.t("Looking for phones…"))

            def listed(phones):
                found.clear()
                for serial, state, name in phones:
                    if serial in known:
                        continue
                    note = {"device": "", "unauthorized": i18n.t("  (allow this PC on the phone, then look again)"),
                            "offline": i18n.t("  (offline, unplug it and plug it back in)")}.get(state, f"  ({state})")
                    localization.add_item(found, f"{name}  ·  {serial}{note}", (serial, state, name))
                localization.set_text(status, "" if found.count() else i18n.t("No phone found yet. Check the cable and that USB "
                                                        "debugging is on, or connect over Wi-Fi below."))

            self.run(mirror.devices, listed, lambda _: localization.set_text(status, i18n.t("adb couldn't list phones")))

        modal.add(label(i18n.t("Over USB"), "Section"))
        modal.add(row(found, button(i18n.t("Look again"), look, kind="secondary")))
        modal.add(status)
        modal.add(label(i18n.t("Over Wi-Fi"), "Section"))
        modal.add(label(i18n.t("On the phone, open Developer options, then Wireless debugging. Type the address it shows. "
                        "The first time, tap Pair device with pairing code and type that address and code too."),
                        "Small", wrap=True))
        address = QLineEdit()
        localization.set_text(address, i18n.t("Address, like 192.168.1.20:41235"), 'setPlaceholderText')
        pairing = QLineEdit()
        localization.set_text(pairing, i18n.t("Pairing address (first time only)"), 'setPlaceholderText')
        code = QLineEdit()
        localization.set_text(code, i18n.t("Code"), 'setPlaceholderText')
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
                localization.set_text(wifi_status, i18n.t("Also type the address from the main Wireless debugging screen in the top box. "
                                    "Its port isn't the pairing one."))
                wifi_status.show()
                return False
            if not wifi and not found.currentData():
                localization.set_text(status, i18n.t("Pick a phone, or type its Wi-Fi address"))
                return False
            if not wifi and found.currentData()[1] != "device":
                localization.set_text(status, i18n.t("The phone hasn't allowed this PC yet. Tap Allow on the phone, then look again."))
                return False
            adding.append(True)
            localization.set_text(status, i18n.t("Connecting…"))

            def work():
                if wifi:
                    if pairing.text().strip() and code.text().strip():
                        ok, message = mirror.pair(pairing.text(), code.text())
                        if not ok:
                            raise OSError(i18n.t("Pairing didn't work: {message}").format(message=message))
                    ok, message = mirror.connect(wifi)
                    if not ok:
                        raise OSError(i18n.t("Couldn't connect: {message}").format(message=message))
                    serial = wifi if ":" in wifi else f"{wifi}:5555"
                    name = next((name for found_serial, _, name in mirror.devices() if found_serial == serial),
                                i18n.t("Phone"))
                else:
                    serial, _, name = found.currentData()
                size = mirror.screen_size(serial)
                if not size:
                    raise OSError(i18n.t("The phone didn't say its screen size. Unlock it and try again."))
                return serial, name, size

            def done(result):
                adding.clear()
                serial, name, (width, height, density) = result
                modal.close_modal()
                instance = instances.create(self.instances, name, device=serial, width=width, height=height,
                                            density=density, block_ads=False)
                self.add_controller(instance)
                self.select(instance.id)
                self.toast(i18n.t('Added {name}. Start it to see its screen.').format(name=instance.name), "good")

            def failed(error):
                adding.clear()
                localization.set_text(status, "")
                localization.set_text(wifi_status if wifi else status, str(error))
                if wifi:
                    wifi_status.show()

            wifi_status.hide()
            self.run(work, done, failed)
            return False

        modal.action(i18n.t("Add phone"), add)
        modal.open()
        look()

    def choose_default_storage(self):
        folder = localization.file_dialog(QFileDialog.getExistingDirectory, self, i18n.t("Default location for new instances"),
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
        localization.set_text(field, i18n.t("The default location") if default_path else i18n.t("The same folder as Androidbox itself"), 'setPlaceholderText')

        def browse():
            folder = localization.file_dialog(QFileDialog.getExistingDirectory, self, i18n.t("Keep this instance's files in"), field.text() or
                                                       default_path or str(Path.home()))
            if folder:
                localization.set_text(field, folder)

        choose = button(i18n.t("Choose…"), browse, kind="secondary")
        default = button(i18n.t("Default"), lambda: localization.set_text(field, default_path), kind="secondary")
        return field, row(field, choose, default)

    def create_instance(self, name, display="Phone", api=installer.DEFAULT_API, preset=None,
                        disk=instances.DISK_SIZES[0], storage_path=""):
        if preset:
            hardware = {key: preset[key] for key in profiles.PRESET_FIELDS if key in preset}
            if hardware.get("api") not in installer.ANDROID_VERSIONS:
                hardware.pop("api", None)
        else:
            width, height, density = instances.RESOLUTIONS[display]
            cores, ram = system.suggested_hardware()
            hardware = {"width": width, "height": height, "density": density, "api": api, "disk": disk,
                        "cores": cores, "ram": ram}
        if storage_path:
            hardware["storage_path"] = storage_path
        instance = instances.create(self.instances, name.strip() or "Android", **hardware)
        self.add_controller(instance)
        self.select(instance.id)
        self.toast(i18n.t('Created {name}. Its first start takes a little longer.').format(name=instance.name), "good")

    def clone_instance(self, controller):
        if controller.instance.real:
            self.toast(i18n.t("That's for Androidbox's own instances, not a connected phone"))
            return
        if controller.state not in ("off", "crashed"):
            self.toast(i18n.t('Stop {name} before cloning it').format(name=controller.instance.name))
            return
        try:
            slot = instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        self.toast(i18n.t('Cloning {name}…').format(name=controller.instance.name))

        def cloned(copy):
            instances.adopt(self.instances, copy)
            self.add_controller(copy)
            self.pages["instances"].refresh()
            self.toast(i18n.t('Created {name}').format(name=copy.name), "good")

        self.run(lambda: instances.clone(controller.instance, slot), cloned)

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
                self.toast(i18n.t("Removed {name}").format(name=instance.name) if instance.real else i18n.t("Deleted {name}").format(name=instance.name), "good")

            popout = self.popouts.get(instance.id)
            if popout:
                popout.close()
            self.toast(i18n.t("Removing {name}…").format(name=instance.name) if instance.real else i18n.t("Deleting {name}…").format(name=instance.name))
            controller.stop(then=stopped)

        if instance.real:
            confirm(self.dialog_parent(), i18n.t('Remove {name}?').format(name=instance.name), i18n.t("Androidbox stops showing this phone and "
                    "takes it off the list. Nothing on the phone is touched."), i18n.t("Remove"), delete, danger=True)
            return
        confirm(self.dialog_parent(), i18n.t('Delete {name}?').format(name=instance.name), i18n.t("This removes the instance with all of its apps "
                "and data. This can't be undone."), i18n.t("Delete"), delete, danger=True)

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
                add(i18n.t('Go to {value}').format(value=PAGES[name][1]), i18n.t("Page"), lambda name=name: self.show_page(name))
        add(i18n.t("Go to All instances"), i18n.t("Page"), lambda: self.select(None))
        add(i18n.t("Go to Profile"), i18n.t("Page"), lambda: self.show_page("profile"))
        if self.prefs["game_list"]:
            add(i18n.t("Go to Game list"), i18n.t("Page"), lambda: self.show_page("gamelist"))
        for other in self.controllers.values():
            name = other.instance.name
            add(i18n.t('Open {name}').format(name=name), i18n.t("Instance"), lambda other=other: self.select(other.instance.id))
            if other.state in ("off", "crashed"):
                add(i18n.t('Start {name}').format(name=name), i18n.t("Instance"), other.start)
            elif other.state == "on":
                add(i18n.t('Stop {name}').format(name=name), i18n.t("Instance"), other.stop)
        for title, method, needs_live in (
                (i18n.t("Take a screenshot"), "screenshot", True), (i18n.t("Record the screen"), "toggle_video", True),
                (i18n.t("Rotate the screen"), "rotate", True), (i18n.t("Full screen"), "toggle_fullscreen", False),
                (i18n.t("Open in its own window"), "toggle_popout", False), (i18n.t("Install apps"), "choose_apps", False),
                (i18n.t("Add files to Downloads"), "choose_files", False), (i18n.t("Save files from Android"), "pull_files", True),
                (i18n.t("Set location"), "choose_location", True), (i18n.t("Shake the device"), "shake", True),
                (i18n.t("Game controls on or off"), "toggle_game_controls", False),
                (i18n.t("Edit game controls"), "edit_controls", False), (i18n.t("Record a macro"), "record_macro", True),
                (i18n.t("Eco mode on or off"), "toggle_eco", False), (i18n.t("Mute on or off"), "toggle_mute", False),
                (i18n.t("Sync input on or off"), "toggle_sync", False), (i18n.t("Keep Androidbox on top"), "toggle_pin", False),
                (i18n.t("Show or hide the inspector"), "toggle_inspector", False)):
            if live or not needs_live:
                add(title, i18n.t("Action"), getattr(self, method))
        if controller:
            page = self.pages["settings"]
            page.refresh(controller)
            for title in page.titles():
                add(title, i18n.t("Setting"), lambda title=title: (self.show_page("settings"), page.search(title)))
            if live:
                for state in controller.emulator.snapshots():
                    add(i18n.t('Load the saved state {state}').format(state=state), i18n.t("Saved state"),
                        lambda state=state: self.load_snapshot(controller, state))
                for macro in macros.load():
                    add(i18n.t('Play the macro {value}').format(value=macro['name']), i18n.t("Macro"),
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
            for kind, at, action, message in (("start", instance.start_at, controller.start, i18n.t("Started")),
                                              ("stop", instance.stop_at, controller.stop, i18n.t("Stopped"))):
                if at == clock and self.scheduled.get((instance.id, kind)) != stamp:
                    self.scheduled[(instance.id, kind)] = stamp
                    action()
                    self.toast(i18n.t('{message} {name} on schedule').format(message=message, name=instance.name))

    def set_automation(self, controller, **changes):
        for key, value in changes.items():
            setattr(controller.instance, key, value)
        controller.save()

    def set_time(self, controller, key, text):
        text = text.strip()
        found = re.fullmatch(r"([01]?\d|2[0-3])[:.]([0-5]\d)", text)
        if text and not found:
            self.toast(i18n.t("Use a time like 08:30, in 24-hour form"), "bad")
            self.refresh_settings()
            self.refresh_tools()
            return
        self.set_automation(controller, **{key: f"{int(found[1]):02d}:{found[2]}" if found else ""})
        self.refresh_settings()
        self.refresh_tools()

    def save_snapshot(self, controller):
        if not controller.on:
            self.toast(i18n.t("Start Android first"), "bad")
            return

        def submit(text):
            name = emulator.snapshot_name(text)
            if name in controller.emulator.snapshots():
                self.toast(i18n.t('There is already a state called {name}. Delete it first').format(name=name), "bad")
                return False
            self.toast(i18n.t('Saving {name}…').format(name=name))
            self.run(lambda: controller.emulator.save_snapshot(name),
                     lambda ok: self.snapshot_done(ok, i18n.t('Saved the state {name}').format(name=name), i18n.t("Couldn't save the state")))

        self.ask(i18n.t("Save the current state"), i18n.t("Keeps this instance exactly as it is now: its apps, its data and what's "
                                           "on screen. Load it later to come back to this moment."),
                 i18n.t("Before the next level"), i18n.t("Save"), submit)

    def snapshot_done(self, ok, success, failure):
        self.toast(success if ok else failure, "good" if ok else "bad")
        self.refresh_settings()
        # Saved states are also listed in the side panel beside the screen
        self.refresh_tools()

    def load_snapshot(self, controller, name):
        if not name or not controller.on:
            self.toast(i18n.t("Start Android first"), "bad")
            return

        def load():
            self.toast(i18n.t('Loading {name}…').format(name=name))
            self.run(lambda: controller.emulator.load_snapshot(name),
                     lambda ok: self.snapshot_done(ok, i18n.t('Back to {name}').format(name=name), i18n.t("Couldn't load that state")))

        confirm(self.dialog_parent(), i18n.t('Go back to {name}?').format(name=name), i18n.t("Everything done in this instance since it was saved "
                "is lost, unless you save the current state first."), i18n.t("Load it"), load)

    def delete_snapshot(self, controller, name):
        if not name:
            return

        def remove():
            if controller.on:
                return controller.emulator.delete_snapshot(name)
            # With Android off there is no console to ask, and a saved state is just a folder
            shutil.rmtree(controller.instance.folder / "snapshots" / name, ignore_errors=True)
            return True

        confirm(self.dialog_parent(), i18n.t('Delete {name}?').format(name=name), i18n.t("The saved state is removed for good."), i18n.t("Delete"),
                lambda: self.run(remove, lambda ok: self.snapshot_done(ok, i18n.t('Deleted {name}').format(name=name),
                                                                       i18n.t("Couldn't delete that state"))), danger=True)

    def collect_diagnostics(self, controller):
        instance = controller.instance
        file, _ = localization.file_dialog(QFileDialog.getSaveFileName, self, i18n.t("Save diagnostics"),
                                              str(documents() / f"{instance.name} diagnostics.zip"),
                                              i18n.t("Zip files (*.zip)"))
        if not file:
            return
        self.toast(i18n.t("Collecting diagnostics…"))

        def done(problems):
            self.toast(i18n.t('Saved {name}. ').format(name=Path(file).name) + (i18n.t('Found {value}: open summary.txt first').format(value=plural(problems, 'known problem')) if problems else i18n.t("No known problems in the log")), "good")

        self.run(lambda: diagnostics.collect(controller.emulator, file), done,
                 lambda error: self.toast(i18n.t("Couldn't save diagnostics: {error}").format(error=error), "bad"))

    def set_hardware(self, controller, **changes):
        # A text box reports "finished" whenever it loses focus, changed or not
        if all(getattr(controller.instance, key) == value for key, value in changes.items()):
            return
        for key, value in changes.items():
            setattr(controller.instance, key, value)
        controller.save()
        if controller.state in ("on", "booting"):
            self.toast(i18n.t("Saved. Restart Android to use it"))

    def test_proxy(self, text):
        self.toast(i18n.t("Testing the proxy…"))
        self.run(lambda: instances.test_proxy(text),
                 lambda result: self.toast(result[1], "good" if result[0] else "bad"),
                 lambda error: self.toast(i18n.t("Couldn't test the proxy: {error}").format(error=error), "bad"))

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
        modal = Modal(self.dialog_parent(), i18n.t("Custom display"),
                      i18n.t("Any size from 320 to 3840 pixels. Density is how large things look: 160 is small, 420 is a "
                      "phone and 640 is huge."))
        fields = {key: QLineEdit(str(getattr(instance, key))) for key in instances.SIZE_LIMITS}
        modal.add(label(i18n.t("Width and height, in pixels"), "Section"))
        modal.add(row(fields["width"], fields["height"]))
        modal.add(label(i18n.t("Density, in dpi"), "Section"))
        modal.add(fields["density"])

        def apply():
            try:
                values = {key: int(field.text()) for key, field in fields.items()}
            except ValueError:
                self.toast(i18n.t("Use whole numbers"), "bad")
                return False
            for key, (low, high) in instances.SIZE_LIMITS.items():
                if not low <= values[key] <= high:
                    self.toast(i18n.t('{value} has to be between {low} and {high}').format(
                            value=DISPLAY_NAMES[key],
                            low=low,
                            high=high), "bad")
                    return False
            self.set_hardware(controller, **values)

        modal.cancel()
        modal.action(i18n.t("Use this display"), apply)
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
                self.toast(i18n.t('{name} gets {size} GB the next time it starts').format(name=instance.name, size=size))

        modal = confirm(self.dialog_parent(), i18n.t("Change storage?"), i18n.t(
                "{name} gets {size} GB, which erases every app and all data on it. This can't be undone.").format(
                name=instance.name,
                size=size), i18n.t("Erase and change"), erase, danger=True)
        modal.closed.connect(self.refresh_settings)

    def ask(self, title, text, default, action, submit):
        modal = Modal(self.dialog_parent(), title, text)
        field = QLineEdit(default)
        field.setMaxLength(profiles.NAME_LIMIT)
        modal.add(field)
        modal.cancel()
        confirm_button = modal.action(action, lambda: submit(field.text()))
        field.returnPressed.connect(confirm_button.click)
        modal.open()
        field.setFocus()
        field.selectAll()

    def edit_mirrors(self, then=None):
        modal = Modal(self.dialog_parent(), i18n.t("Download mirrors"),
                      "Other places to get Android from when Google's servers are slow or blocked, one web address "
                      "per line. They're tried in order after Google. Downloads are still checked against the "
                      "checksums in the package list, whichever source they came from. Example: "
                      "https://mirrors.cloud.tencent.com/AndroidSDK/")
        field = QPlainTextEdit("\n".join(self.prefs["mirrors"]))
        localization.set_text(field, "https://mirrors.cloud.tencent.com/AndroidSDK/", 'setPlaceholderText')
        field.setMinimumHeight(110)
        modal.add(field)
        modal.cancel()

        def save():
            lines = [line.strip() for line in field.toPlainText().splitlines() if line.strip()]
            valid = [mirror for mirror in map(installer.normalize_mirror, lines) if mirror]
            if len(valid) < len(lines):
                self.toast(i18n.t("Skipped lines that aren't web addresses starting with http:// or https://"), "bad")
            self.set_pref("mirrors", valid)
            self.toast(i18n.n("Using {count} mirror after Google", "Using {count} mirrors after Google", len(valid)) if valid
                       else i18n.t("Downloading from Google only"), "good")
            if then:
                then()

        modal.action(i18n.t("Save"), save)
        modal.open()
        field.setFocus()

    def show_profile_name(self):
        name = profiles.active()
        self.profile_chip.show_profile(name, instances.initials(name))

    def open_profile_menu(self):
        menu = QMenu(self)
        current = profiles.active()
        for name in profiles.names():
            action = localization.add_action(menu, name)
            action.setCheckable(True)
            action.setChecked(name == current)
            action.triggered.connect(lambda _=False, target=name: self.switch_profile(target))
        menu.addSeparator()
        localization.add_action(menu, i18n.t("Manage profiles…"), lambda: self.show_page("profile"))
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
        if any(phone.editing for phone in self.phones()):
            return
        if profiles.changed_outside():
            self.reload_profile()
            self.toast(i18n.t("Your profile was updated from another PC"))

    def switch_profile(self, name):
        if name == profiles.active():
            return
        profiles.activate(name)
        self.reload_profile()
        self.toast(i18n.t('Switched to {name}').format(name=name), "good")

    def new_profile(self):
        def submit(text):
            try:
                name = profiles.create(text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.switch_profile(name)

        self.ask(i18n.t("New profile"), i18n.t("Start fresh with your own game controls, macros and presets."), "", i18n.t("Create"), submit)

    def rename_profile(self, name):
        def submit(text):
            try:
                profiles.rename(name, text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.reload_profile()

        self.ask(i18n.t("Rename profile"), i18n.t('A new name for {name}.').format(name=name), name, i18n.t("Rename"), submit)

    def duplicate_profile(self, name):
        def submit(text):
            try:
                profiles.duplicate(name, text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.pages["profile"].refresh()
            self.toast(i18n.t('Created {value}').format(value=text.strip()), "good")

        self.ask(i18n.t("Duplicate profile"), i18n.t('Copy {name} with all of its layouts, macros and presets.').format(name=name),
                 profiles.unique(f"{name} copy"), i18n.t("Duplicate"), submit)

    def delete_profile(self, name):
        if len(profiles.names()) < 2:
            self.toast(i18n.t("Keep at least one profile"), "bad")
            return
        layouts, saved, presets = profiles.summary(name)
        note = i18n.t(" It is deleted on every PC that syncs it.") if profiles.syncing() else ""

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
            self.toast(i18n.t('Deleted {name}').format(name=name), "good")

        confirm(self.dialog_parent(), i18n.t('Delete {name}?').format(name=name), i18n.t(
                "This removes its {layouts} game layouts, {saved} macros and {presets} presets. This can't be "
                'undone.{note}').format(layouts=layouts, saved=saved, presets=presets, note=note), i18n.t("Delete"), delete, danger=True)

    def export_profile(self, name):
        file, _ = localization.file_dialog(QFileDialog.getSaveFileName, self, i18n.t("Export profile"), str(documents() / f"{name}{profiles.EXTENSION}"),
                                              PROFILE_FILTER)
        if file:
            profiles.export(name, file)
            self.toast(i18n.t('Saved {name} to {name2}').format(name=name, name2=Path(file).name), "good")

    def import_profile(self):
        file, _ = localization.file_dialog(QFileDialog.getOpenFileName, self, i18n.t("Import a profile"), str(documents()), PROFILE_FILTER)
        if not file:
            return
        try:
            name = profiles.import_profile(file)
        except (OSError, ValueError) as error:
            self.toast(str(error), "bad")
            return
        self.pages["profile"].refresh()
        self.toast(i18n.t('Imported {name}. Switch to it whenever you like').format(name=name), "good")

    def choose_sync_folder(self):
        start = profiles.sync_folder() or str(Path.home())
        folder = localization.file_dialog(QFileDialog.getExistingDirectory, self, i18n.t("Choose a sync folder"), start)
        if not folder or Path(folder) == Path(profiles.sync_folder() or "."):
            return
        try:
            uploaded, found = profiles.start_sync(folder)
        except OSError as error:
            self.toast(i18n.t("Couldn't use that folder: {error}").format(error=error), "bad")
            return
        self.reload_profile()
        parts = []
        if uploaded:
            parts.append(i18n.t('added {value} from this PC').format(value=plural(uploaded, 'profile')))
        if found:
            parts.append(i18n.t('found {value} already there').format(value=plural(found, 'profile')))
        self.toast(i18n.t('Syncing through {name}').format(name=Path(folder).name) + (f": {', '.join(parts)}" if parts else ""), "good")

    def stop_syncing(self):
        try:
            profiles.stop_sync()
        except OSError as error:
            self.toast(i18n.t("Couldn't copy your profiles back: {error}").format(error=error), "bad")
            return
        self.reload_profile()
        self.toast(i18n.t("Sync is off. This PC keeps its own copy of your profiles"), "good")

    def save_preset(self, controller):
        instance = controller.instance

        def submit(text):
            try:
                name = profiles.save_preset(text, instance)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.toast(i18n.t('Saved the preset {name} to {value}').format(name=name, value=profiles.active()), "good")

        self.ask(i18n.t("Save as a preset"), i18n.t("Name it, and it shows up when you create an instance."), instance.name, i18n.t("Save"),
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
            self.toast(i18n.t("Started from the {name} layout. Move each control onto the game's button").format(name=name), "good")

        if keymap.load(package):
            confirm(self.dialog_parent(), i18n.t("Replace this game's controls?"),
                    i18n.t('The {name} layout takes the place of the controls you set up for {package}.').format(
                            name=name,
                            package=package), i18n.t("Replace"), apply,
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
        parts = [part for part, there in ((i18n.t("a frame rate"), listed.get("fps")), (i18n.t("controls"), listed.get("controls")))
                 if there]
        self.offer.show_offer(i18n.t('The game list has {value} for {value2}. Use them?').format(
                value=i18n.t(' and ').join(parts),
                value2=listed['name']),
                              i18n.t("Use them"), lambda: self.use_game_setup(controller, package))

    def open_link(self, url):
        QDesktopServices.openUrl(QUrl(url))

    def open_in_play(self, controller, package):
        def opened(result):
            code, output = result
            if code != 0:
                self.toast(i18n.t("Google Play didn't open: {value}").format(
                        value=output.splitlines()[-1] if output else i18n.t('no answer')), "bad")
                return
            self.select(controller.instance.id)

        self.run(lambda: controller.emulator.open_url(gamelist.play_link(package)), opened,
                 lambda error: self.toast(i18n.t("Google Play didn't open: {error}").format(error=error), "bad"))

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
            self.toast(i18n.t("Using the game list's {value} for {value2}").format(
                    value=i18n.t(' and ').join(i18n.t(part) for part in changed),
                    value2=listed['name']), "good")

        if listed.get("controls") and keymap.load(package):
            confirm(self.dialog_parent(), i18n.t("Replace this game's controls?"),
                    i18n.t(
                            "The game list's layout takes the place of the controls you set up for {value}. "
                            'Export yours first on the Controls page if you want to keep them.').format(
                            value=listed['name']), i18n.t("Replace"), apply, danger=True)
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
            self.offer.show_offer(i18n.t("The game list doesn't say how {name} runs on {value} yet. Add what you saw?").format(
                    name=name,
                    value=gamelist.android_name(api)), i18n.t("Draft it"),
                                  lambda: self.share_to_game_list(api, package, name, record))

        self.run(look, noted, lambda _: None)

    def share_to_game_list(self, api, package, name, record=None):
        modal = Modal(self.dialog_parent(), i18n.t("Share to the game list"),
                      i18n.t("Makes an entry with how this game runs here, its frame rate and its controls, for the game "
                      "list on GitHub. Only share what you have checked yourself.")
                      + (i18n.t(" Androidbox filled in what it saw while you played; change anything that's wrong.")
                         if record else ""), width=520)
        title = QLineEdit(name)
        title.setMaxLength(gamelist.NAME_LIMIT)
        works = QComboBox()
        for value, words in gamelist.WORKS.items():
            localization.add_item(works, words, value)
        notes = QLineEdit(gamelist.guess_notes(record) if record else "")
        notes.setMaxLength(gamelist.NOTES_LIMIT)
        localization.set_text(notes, i18n.t("Anything worth knowing: a setting to change, what doesn't work"), 'setPlaceholderText')
        if record:
            works.setCurrentIndex(works.findData(gamelist.guess_works(record)))
        modal.add(label(i18n.t("Name"), "Section"))
        modal.add(title)
        modal.add(label(i18n.t('How it runs on {value}').format(value=gamelist.android_name(api)), "Section"))
        modal.add(works)
        modal.add(label(i18n.t("Notes"), "Section"))
        modal.add(notes)
        modal.cancel()

        def made():
            entry = gamelist.entry_for(package, title.text() or name, works.currentData(), notes.text(),
                                       android=api, fps=profiles.game(package).get("fps", 0))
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
            self.toast(i18n.t("GitHub opened with the entry filled in. Commit it there to open the pull request"), "good")

        def save():
            entry = made()
            if not entry:
                return False
            file, _ = localization.file_dialog(QFileDialog.getSaveFileName, self, i18n.t("Save the game list entry"),
                                                  str(documents() / f"{package}.json"), LAYOUT_FILTER)
            if not file:
                return False
            Path(file).write_text(json.dumps(entry, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            finished()
            done = Modal(self.dialog_parent(), i18n.t("Saved"),
                         i18n.t(
                                 '{name} is ready. Add it to the games folder on GitHub in a pull request, or '
                                 'upload it there with Add file, and it shows up for everyone once it is merged.').format(
                                 name=Path(file).name))
            done.cancel(i18n.t("Close"))
            done.action(i18n.t("Open the games folder"), lambda: self.open_link(gamelist.CONTRIBUTE))
            done.open()

        modal.action(i18n.t("Save file…"), save, kind="secondary")
        modal.action(i18n.t("Send on GitHub"), send)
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
            self.toast(i18n.t('Stopped {value}').format(value=app_name(package)) if ok else i18n.t("Couldn't stop {value}").format(value=app_name(package)),
                       "good" if ok else "bad")

        self.run(lambda: controller.emulator.force_stop(package), finished)

    def pick_apps(self, controller):
        files, _ = localization.file_dialog(QFileDialog.getOpenFileNames, self, i18n.t("Install apps"), str(documents()),
                                                i18n.t("Android apps (*.apk *.apkm *.xapk *.apks);;All files (*)"))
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
            self.toast(i18n.n("Stopped {count} app", "Stopped {count} apps", count), "good")

        self.run(stop, finished)

    def clear_app_data(self, controller, package):
        def clear():
            def finished(ok):
                controller.running.discard(package)
                self.toast(i18n.t("Cleared {value}'s data").format(value=app_name(package)) if ok else i18n.t("Couldn't clear {value}").format(value=app_name(package)),
                           "good" if ok else "bad")

            self.run(lambda: controller.emulator.clear_data(package), finished)

        confirm(self.dialog_parent(), i18n.t("Clear {value}'s data?").format(value=app_name(package)),
                i18n.t("Its saved games, settings and sign-ins on this instance are erased. The app stays installed."),
                i18n.t("Clear data"), clear, danger=True)

    def uninstall_app(self, controller, package):
        def uninstall():
            def finished(ok):
                controller.apps = None
                if self.page == "library":
                    self.show_page("library")
                text = i18n.t('Removed {value}').format(value=app_name(package)) if ok else i18n.t("Couldn't remove {package}").format(package=package)
                self.toast(text, "good" if ok else "bad")

            self.run(lambda: controller.emulator.uninstall(package), finished)

        confirm(self.dialog_parent(), i18n.t('Uninstall {value}?').format(value=app_name(package)), i18n.t("Its data on this instance goes with it."),
                i18n.t("Uninstall"), uninstall, danger=True)

    def shortcut_for(self, controller, package=None):
        instance = controller.instance
        name = app_name(package) if package else instance.name
        title = re.sub(r'[\\/:*?"<>|]', "", f"{name} on {instance.name}" if package else f"{name} (Androidbox)").strip()
        arguments = ["--instance", instance.id] + (["--launch", package, "--fullscreen"] if package else [])
        desktop = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation))
        text = i18n.t('Opens {name} in Androidbox').format(name=name) if package else i18n.t('Starts {name} in Androidbox').format(name=instance.name)
        self.run(lambda: system.shortcut(desktop / f"{title}{system.SHORTCUT_SUFFIX}", arguments, text),
                 lambda _: self.toast(i18n.t('Put {title} on your desktop').format(title=title), "good"),
                 lambda error: self.toast(i18n.t("Couldn't make the shortcut: {error}").format(error=error), "bad"))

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
        if not quiet:
            self.bring_back()
        controller = self.find_instance(request.get("instance")) or (self.active() if request.get("launch") else None)
        if request.get("instance") and not controller:
            self.toast(i18n.t("There's no instance called {value}").format(value=request['instance']), "bad")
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

    def setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(QIcon(str(paths.ICON)), self)
        localization.set_text(self.tray, "Androidbox", 'setToolTip')
        self.tray_menu = QMenu()
        self.tray_menu.aboutToShow.connect(self.fill_tray_menu)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(lambda reason: reason in (QSystemTrayIcon.ActivationReason.Trigger,
                                                              QSystemTrayIcon.ActivationReason.DoubleClick)
                                    and self.bring_back())
        self.update_tray()

    def tray_active(self):
        return bool(self.tray and self.tray.isVisible())

    def update_tray(self):
        if self.tray:
            self.tray.setVisible(self.prefs["close_to_tray"] or self.background)

    def fill_tray_menu(self):
        menu = self.tray_menu
        menu.clear()
        localization.add_action(menu, i18n.t("Open Androidbox"), self.bring_back)
        menu.addSeparator()
        for controller in self.controllers.values():
            verb = i18n.t("Stop") if controller.state not in ("off", "crashed") else i18n.t("Start")
            localization.add_action(menu, f"{verb} {controller.instance.name}", lambda c=controller: self.toggle_controller(c))
        menu.addSeparator()
        localization.add_action(menu, i18n.t("Quit Androidbox"), self.quit_app)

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

    def hide_to_tray(self):
        self.hidden_popouts = [popout for popout in self.popouts.values() if popout.isVisible()]
        for popout in self.hidden_popouts:
            popout.hide()
        self.hide()
        self.set_relaxed(True)

    def update_hotkeys(self, announce=False):
        wanted, labels = {}, {}
        if self.prefs["boss_key"]:
            wanted[self.prefs["boss_key"]] = self.boss
            labels[self.prefs["boss_key"]] = i18n.t("Androidbox: hide everything (boss key)")
        for macro in macros.load():
            if macro.get("global") and macro.get("hotkey") and macro["hotkey"] not in wanted:
                wanted[macro["hotkey"]] = lambda text=macro["hotkey"]: self.global_macro(text)
                labels[macro["hotkey"]] = i18n.t('Androidbox macro: {value}').format(value=macro.get('name') or macro['hotkey'])
        # The answer can take a while on Linux, where the desktop may ask the user first
        self.announce_hotkeys = self.announce_hotkeys or announce
        self.hotkeys.set(wanted, labels)

    def hotkeys_answered(self, refused, why):
        announce, self.announce_hotkeys = self.announce_hotkeys, False
        if not refused or not announce:
            return
        keys = ", ".join(refused)
        if why == UNSUPPORTED:
            self.toast(i18n.t("This desktop doesn't let a program listen for shortcuts while another one is in front. Adding "
                       "yourself to the input group makes it possible: sudo usermod -aG input $USER, then sign in "
                       "again"), "bad")
        elif why == DECLINED:
            self.toast(i18n.t(
                    "The desktop didn't give Androidbox {keys}. You can allow it in the desktop's shortcut "
                    'settings').format(keys=keys), "bad")
        elif native.WINDOWS:
            self.toast(i18n.t(
                    "Windows won't give Androidbox {keys}. Use Ctrl, Alt, Shift or Win with a key, and one no "
                    'other program has taken').format(keys=keys), "bad")
        else:
            self.toast(i18n.t(
                    "Androidbox couldn't take {keys}. Use Ctrl, Alt, Shift or Super with a key, and one no other "
                    'program has taken').format(keys=keys), "bad")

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
            self.toast(i18n.t("{value} wouldn't allow that: {error}").format(value=i18n.t(system.SIGN_IN_NAME).capitalize(), error=error), "bad")
            return
        self.toast(i18n.t("Androidbox will open in the tray when you sign in") if enabled else i18n.t('Androidbox no longer starts with {SIGN_IN_NAME}').format(
                SIGN_IN_NAME=i18n.t(system.SIGN_IN_NAME)))

    def move_files(self):
        if any(controller.state not in ("off", "crashed") for controller in self.controllers.values()):
            self.toast(i18n.t("Stop every Android first"), "bad")
            return
        folder = localization.file_dialog(QFileDialog.getExistingDirectory, self, i18n.t("Choose where Androidbox keeps its files"),
                                                  str(paths.HOME.parent))
        if not folder:
            return
        target = relocate.target_for(folder)
        confirm(self.dialog_parent(), i18n.t("Move Androidbox's files?"),
                i18n.t(
                        'Everything moves to {target}. That can take a few minutes, and Androidbox restarts when '
                        "it's done. The old copy is deleted after the restart.").format(
                        target=target), i18n.t("Move"), lambda: self.start_move(folder))

    def start_move(self, folder):
        progress = Progress(self.dialog_parent(), i18n.t("Moving files"), i18n.t("Copying Android's files to the new place."))

        def moved(target):
            progress.close_modal()
            modal = Modal(self.dialog_parent(), i18n.t("Files moved"), i18n.t('Androidbox now keeps its files in {target}. It has to restart to use them.').format(
                    target=target), dismissable=False)
            modal.action(i18n.t("Restart Androidbox"), self.restart)
            modal.open()

        self.run(lambda: relocate.move(folder, self.byte_progress(progress)), moved,
                 lambda error: progress.done(i18n.t("Couldn't move the files"), str(error)))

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
        self.toast(i18n.t("Press F11 to leave full screen"))

    def closeEvent(self, event):
        event.ignore()
        if self.prefs["close_to_tray"] and self.tray_active() and not self.closing:
            self.hide_to_tray()
            if not self.told_about_tray:
                self.told_about_tray = True
                self.tray.showMessage(i18n.t("Androidbox is still running"), i18n.t("Open it again from the tray icon. Quit from "
                                      "there to shut Android down."), QSystemTrayIcon.MessageIcon.Information, 5000)
            return
        self.quit_app()

    def quit_app(self, patience=90, progress=None):
        if self.closing:
            return
        self.closing = True
        # A watchdog thread, not a Qt timer: it still fires if the UI thread or the event loop is stuck
        watchdog = threading.Timer(patience + 5, os._exit, (0,))
        watchdog.daemon = True
        watchdog.start()
        self.hotkeys.set({})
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
