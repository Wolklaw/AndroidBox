"""Desktop GUI localization using standard-library gettext.

The CLI, MCP helper, logs and saved data stay in English: only the GUI startup (androidbox/ui/app.py) calls use().
"""
import gettext
import locale
import os
import sys

from . import paths

DOMAIN = "androidbox"
LOCALES_DIR = paths.BUNDLE / "androidbox" / "locales"
SYSTEM = "system"

# Endonyms shown in the language picker. Languages are discovered from androidbox/locales/<lang>/LC_MESSAGES/;
# adding a catalog there makes it selectable with no other code change (add its display name here if missing).
LANGUAGE_NAMES = {
    "en": "English",
    "fr": "Français",
    "it": "Italiano",
}

_current = "en"
_translations = gettext.NullTranslations()
_qt_translator = None


def _normalize(code):
    return (code or "").strip().replace("-", "_").split(".")[0].split("@")[0]


def available():
    """Language codes that can be selected right now: always 'en', plus every compiled catalog in locales/."""
    found = ["en"]
    if LOCALES_DIR.is_dir():
        for entry in sorted(LOCALES_DIR.iterdir()):
            if entry.is_dir() and (entry / "LC_MESSAGES" / f"{DOMAIN}.mo").is_file():
                code = _normalize(entry.name)
                if code and code not in found:
                    found.append(code)
    return found


def display_name(code):
    return LANGUAGE_NAMES.get(code, code)


def choices():
    """(label, value) pairs for the Interface language dropdown."""
    return [(_("System"), SYSTEM), *[(display_name(code), code) for code in available()]]


def _match(tag, codes):
    normalized = _normalize(tag)
    if not normalized or normalized.lower() in ("c", "posix"):
        return None
    lowered = {code.lower(): code for code in codes}
    if normalized.lower() in lowered:
        return lowered[normalized.lower()]
    base = normalized.split("_")[0].lower()
    if base in lowered:
        return lowered[base]
    return None


def _candidate_system_tags():
    tags = []
    qt_core = sys.modules.get("PySide6.QtCore")
    if qt_core is not None:
        try:
            tags.extend(qt_core.QLocale.system().uiLanguages())
        except Exception:
            pass
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var)
        if value:
            tags.append(value)
    language_env = os.environ.get("LANGUAGE")
    if language_env:
        tags = language_env.split(":") + tags
    try:
        loc = locale.getlocale()[0]
        if loc:
            tags.append(loc)
    except Exception:
        pass
    return tags


def system_language():
    """Best matching available language for the OS locale, or 'en'."""
    codes = available()
    for tag in _candidate_system_tags():
        matched = _match(tag, codes)
        if matched:
            return matched
    return "en"


def resolve(choice):
    """Turn a saved preference ('system', 'en', 'fr', ...) into an available language code."""
    if not choice or choice == SYSTEM:
        return system_language()
    return _match(str(choice), available()) or "en"


def use(choice):
    """Activate a language for _(), ngettext(), pgettext() and npgettext(). Defaults to English on unknown codes."""
    global _current, _translations
    code = resolve(choice)
    _current = code
    if code == "en":
        _translations = gettext.NullTranslations()
    else:
        _translations = gettext.translation(DOMAIN, localedir=str(LOCALES_DIR), languages=[code], fallback=True)
    return code


def current():
    return _current


def _(message):
    return _translations.gettext(message)


def N_(message):
    """Mark a module-level string for extraction without translating it at import time."""
    return message


def ngettext(singular, plural, n):
    return _translations.ngettext(singular, plural, n)


def pgettext(context, message):
    return _translations.pgettext(context, message)


def npgettext(context, singular, plural, n):
    return _translations.npgettext(context, singular, plural, n)


def install_qt_translator(app, lang=None):
    """Install Qt's own qtbase translation so standard dialogs and context menus follow the chosen language."""
    global _qt_translator
    from PySide6.QtCore import QLibraryInfo, QTranslator

    if _qt_translator is not None:
        app.removeTranslator(_qt_translator)
        _qt_translator = None
    code = resolve(lang) if lang is not None else _current
    if code == "en":
        return None
    translations_path = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    translator = QTranslator(app)
    for name in (f"qtbase_{code}", f"qtbase_{code.split('_')[0]}"):
        if translator.load(name, translations_path):
            app.installTranslator(translator)
            _qt_translator = translator
            return translator
    return None
