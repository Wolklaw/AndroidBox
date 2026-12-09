"""Explicit text bindings for Qt. Updating labels never rebuilds a page or its controls."""
import weakref

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtWidgets import QApplication, QLineEdit, QListWidget, QListWidgetItem

from .. import i18n

_BINDINGS = weakref.WeakKeyDictionary()


def set_text(widget, text, method="setText"):
    if isinstance(widget, QListWidgetItem):
        widget.androidbox_text = text
        widget.setText(i18n.render(text))
        return widget
    bindings = _BINDINGS.setdefault(widget, {})
    # Text entered by the user belongs to the user, including after a language change.
    if method == "setText" and isinstance(widget, QLineEdit):
        bindings.pop(method, None)
        widget.setText(i18n.render(text))
        return widget
    if isinstance(text, i18n.Message):
        bindings[method] = text
    else:
        bindings.pop(method, None)
    getattr(widget, method)(i18n.render(text))
    return widget


def add_action(menu, text, *args):
    action = menu.addAction(i18n.render(text), *args)
    set_text(action, text)
    return action


def add_item(combo, text, *args):
    index = combo.count()
    combo.addItem(i18n.render(text), *args)
    bindings = _BINDINGS.setdefault(combo, {})
    key = ("item", index)
    if isinstance(text, i18n.Message):
        bindings[key] = text
    else:
        bindings.pop(key, None)


def refresh():
    for widget in QApplication.allWidgets():
        if isinstance(widget, QListWidget):
            for index in range(widget.count()):
                item = widget.item(index)
                if hasattr(item, "androidbox_text"):
                    item.setText(i18n.render(item.androidbox_text))
    # Block combo signals: translating a label must never alter hardware or saved preferences.
    for widget, bindings in list(_BINDINGS.items()):
        try:
            blocked = widget.blockSignals(True) if hasattr(widget, "blockSignals") else None
            try:
                for method, text in bindings.items():
                    if isinstance(method, tuple):
                        if method[1] < widget.count():
                            widget.setItemText(method[1], i18n.render(text))
                    else:
                        getattr(widget, method)(i18n.render(text))
                if hasattr(widget, "retheme"):
                    widget.retheme()
                if hasattr(widget, "update"):
                    widget.update()
            finally:
                if blocked is not None:
                    widget.blockSignals(blocked)
        except RuntimeError:
            # deleteLater may already have disposed of the C++ widget.
            _BINDINGS.pop(widget, None)

    for widget in QApplication.allWidgets():
        if hasattr(widget, "retranslate"):
            widget.retranslate()


def text_widget(cls, text, *args):
    widget = cls(i18n.render(text), *args)
    return set_text(widget, text)


def use(selected):
    app = QApplication.instance()
    i18n.use(selected, QLocale.system().name())
    previous = getattr(app, "androidbox_translator", None)
    if previous is not None:
        app.removeTranslator(previous)
        previous.deleteLater()
    translator = QTranslator(app)
    if i18n.language != "en" and translator.load("qtbase_" + i18n.language,
                                               QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(translator)
    app.androidbox_translator = translator


def add_menu(menu, text):
    child = menu.addMenu(i18n.render(text))
    set_text(child, text, "setTitle")
    return child


def source(widget, method="setText"):
    return _BINDINGS.get(widget, {}).get(method, widget.text())


def file_dialog(method, *args):
    return method(*(i18n.render(arg) for arg in args))
