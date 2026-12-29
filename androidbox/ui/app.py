import json
import os
import sys

from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from .. import VERSION, i18n, native, paths, settings, system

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
    _ = i18n._
    box = QMessageBox()
    box.setWindowTitle(TITLE)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setText(_("Androidbox's files aren't there"))
    box.setInformativeText(_("Androidbox keeps its files in {home}, and that folder isn't available. If it's on a "
                             "drive that's unplugged, connect it and open Androidbox again. Or start fresh in the "
                             "default folder.").format(home=paths.HOME))
    fresh = box.addButton(_("Use the default folder"), QMessageBox.ButtonRole.AcceptRole)
    box.addButton(_("Quit"), QMessageBox.ButtonRole.RejectRole)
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
    saved = settings.read(paths.SETTINGS) if not paths.home_missing() else {}
    # Set the language before any UI module is imported so module-level labels and Qt dialogs use it
    i18n.use(saved.get("language"))
    i18n.install_qt_translator(app)
    from . import theme, widgets
    from .theme import Fonts, stylesheet
    from .window import MainWindow
    # The theme is chosen before any window exists, so everything is built in its colours
    theme.use(saved.get("theme"))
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
