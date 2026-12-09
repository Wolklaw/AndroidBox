"""Application messages, independent of Qt. English is always the fallback.

Only the GUI selects a language; importing this module does not change CLI output.
See locales/README.md for the translation workflow.
"""
import gettext
import struct
from pathlib import Path

LOCALES = Path(__file__).with_name("locales")
_translation = gettext.NullTranslations()
language = "en"


def use(selected="system", system_language="en"):
    global _translation, language
    code = system_language if selected == "system" else selected
    code = code.replace("-", "_").split("_")[0] if isinstance(code, str) else "en"
    language = code if code in ("en", "ru") else "en"
    try:
        _translation = gettext.translation("androidbox", LOCALES, languages=[language])
    except (OSError, EOFError, ValueError, UnicodeError, struct.error):
        _translation = gettext.NullTranslations()
        language = "en"
    return language


class Message(str):
    """A string retaining its source and arguments so open widgets can be translated again.

    No language-specific strings are written into settings or other application data.
    """
    def __new__(cls, source, values=None, plural=None, count=None, context=None, parts=None):
        obj = super().__new__(cls, source)
        obj.source, obj.values = source, values or {}
        obj.plural, obj.count, obj.context, obj.parts = plural, count, context, parts
        try:
            initial = obj.render()
        except (KeyError, ValueError, IndexError, TypeError):
            # n(...).format(package=...) can supply the other fields in a second step.
            initial = source
        result = super().__new__(cls, initial)
        result.__dict__.update(obj.__dict__)
        return result

    def render(self, translator=None):
        translator = _translation if translator is None else translator
        if self.parts is not None:
            text = "".join(render(part, translator) for part in self.parts)
            return text.capitalize() if getattr(self, "capitalized", False) else text
        if self.plural is not None:
            text = translator.ngettext(self.source, self.plural, self.count)
        elif self.context:
            text = translator.pgettext(self.context, self.source)
        else:
            text = translator.gettext(self.source)
        if self.values:
            values = {key: render(value, translator) if isinstance(value, Message) else value
                      for key, value in self.values.items()}
            try:
                return text.format(**values)
            except (KeyError, ValueError, IndexError, AttributeError, TypeError):
                # A bad external catalog must not prevent a download or a dialog from working.
                return self.source.format(**values)
        return text

    def format(self, **values):
        return Message(self.source, {**self.values, **values}, self.plural, self.count, self.context)

    def __str__(self):
        return self.render()

    def __format__(self, spec):
        return format(self.render(), spec)

    def __add__(self, other):
        return Message("", parts=(self, other))

    def __radd__(self, other):
        return Message("", parts=(other, self))

    def join(self, values):
        parts = []
        for value in values:
            if parts:
                parts.append(self)
            parts.append(value)
        return Message("", parts=tuple(parts))

    def capitalize(self):
        result = Message("", parts=(self,))
        result.capitalized = True
        return result

    def lower(self):
        return self.render().lower()


def render(value, translator=None):
    return value.render(translator) if isinstance(value, Message) else value


def english(value):
    return render(value, gettext.NullTranslations())


def t(source):
    return source if isinstance(source, Message) else Message(source)


def p(context, source):
    return Message(source, context=context)


def n(singular, plural, count):
    return Message(singular, {"count": count}, plural=plural, count=count)


def mark(source):
    """Mark a label for extraction while keeping constants and dictionary keys unchanged."""
    return source


def plural_forms(singular, plural):
    return singular, plural
