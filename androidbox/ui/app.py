import json
import os
import sys

from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from .. import i18n
from . import localization
from .. import VERSION, native, paths, settings, system
from . import theme, widgets
from .theme import Fonts, stylesheet
from .window import MainWindow

TITLE = "Androidbox"
REQUESTS = "Androidbox-requests"


def parse(arguments):
    # Done by hand: the windowed exe has no console, and argparse reports mistakes by printing to one
    request = {"instance": None, "launch": None, "background": False, "fullscreen": False,
               "stop": False, "start_all": False, "stop_all": False}
    items = iter(arguments)
    for item in items:
        if item == "--background":
            request["background"] = True
        elif item == "--fullscreen":
            request["fullscreen"] = True
        elif item in ("--stop", "--start-all", "--stop-all"):
            request[item[2:].replace("-", "_")] = True
            if item == "--stop":
                request["instance"] = next(items, None)
        elif item in ("--instance", "--launch"):
            request[item[2:]] = next(items, None)
    return request


def hand_over(request):
    # The copy that is already running does what this one was asked to, such as opening a game
    socket = QLocalSocket()
    socket.connectToServer(REQUESTS)
    if socket.waitForConnected(2000):
        socket.write(json.dumps(request).encode())
        socket.waitForBytesWritten(2000)
        socket.disconnectFromServer()
        return True
    native.show_existing_window(TITLE)
    return False


def listen(window):
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(REQUESTS)
    server.listen(REQUESTS)

    def received():
        while connection := server.nextPendingConnection():
            connection.waitForReadyRead(500)
            try:
                window.handle_request(json.loads(bytes(connection.readAll()).decode()))
            except ValueError:
                pass
            connection.disconnectFromServer()

    server.newConnection.connect(received)
    return server


def files_missing():
    box = QMessageBox()
    localization.set_text(box, TITLE, 'setWindowTitle')
    box.setIcon(QMessageBox.Icon.Warning)
    localization.set_text(box, i18n.t("Androidbox's files aren't there"))
    localization.set_text(box, i18n.t(
            "Androidbox keeps its files in {HOME}, and that folder isn't available. If it's on a drive that's "
            'unplugged, connect it and open Androidbox again. Or start fresh in the default folder.').format(
            HOME=paths.HOME), 'setInformativeText')
    fresh = box.addButton(i18n.t("Use the default folder"), QMessageBox.ButtonRole.AcceptRole)
    box.addButton(i18n.t("Quit"), QMessageBox.ButtonRole.RejectRole)
    box.exec()
    if box.clickedButton() is fresh:
        paths.LOCATION.unlink(missing_ok=True)
        system.restart()


def main():
    if "--version" in sys.argv[1:]:
        print(f"Androidbox {VERSION}")
        return
    app = QApplication(sys.argv)
    request = parse(sys.argv[1:])
    if native.another_copy_running(TITLE):
        hand_over(request)
        return
    native.name_process(app, TITLE)
    app.setApplicationName(TITLE)
    app.setWindowIcon(QIcon(str(paths.ICON)))
    app.setQuitOnLastWindowClosed(False)
    localization.use(settings.read(paths.SETTINGS).get("language", "system")
                     if not paths.home_missing() else "system")
    # The theme is chosen before any window exists, so everything is built in its colours
    theme.use(settings.read(paths.SETTINGS).get("theme") if not paths.home_missing() else None)
    widgets.refresh_colors()
    Fonts.load()
    app.setStyleSheet(stylesheet())
    if paths.home_missing():
        files_missing()
        return
    window = MainWindow(background=request["background"], request=request)
    server = listen(window)
    if not (request["background"] and window.tray_active()):
        window.show()
    else:
        window.set_relaxed(True)
    code = app.exec()
    server.close()
    # Leftover worker threads or gRPC channels must never keep a closed window alive as a hidden process
    sys.stdout and sys.stdout.flush()
    os._exit(code)
