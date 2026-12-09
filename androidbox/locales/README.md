# Translating Androidbox

The GUI supports English and Russian. Choose **All instances → Everywhere → Interface language**.
The default is **System language**: Russian for a Russian system locale, English otherwise. The choice is
saved in this PC's settings, not in a synced profile. Switching languages updates the existing windows;
it does not restart Android, rebuild pages or change values entered in a dialog.

## Where things live

- `androidbox/i18n.py` uses Python's standard `gettext`. It has no Qt dependency and does not select the
  system language on import. The CLI and MCP helper therefore keep their English text and existing formats.
- `androidbox/ui/localization.py` binds messages to Qt text properties. Its weak references do not keep
  closed widgets alive. Combo labels are updated with signals blocked, leaving their data and selection alone.
- `androidbox.pot` is the English template. Each language has `LANG/LC_MESSAGES/androidbox.po` and a compiled
  `androidbox.mo`. Commit both: running or packaging the app requires neither gettext tools nor a build step.
- Windows collects this directory through the PyInstaller spec. Linux's existing package copy includes it.
  Qt's own `qtbase` translation supplies standard dialog and context-menu text when available.

English is always the fallback for an unknown language or message, or a missing/unreadable catalog.
A translated template with bad formatting falls back to its English template. Catalog checks catch these
errors before a contribution is merged. External tool output, Android logs, release notes and community
content stay in the language supplied by their author.

## Writing a message

Use complete sentences with named fields, rather than translating fragments or an already formatted string:

```python
message = i18n.t("Saved {name} to {name2}").format(name=name, name2=destination)
widget = label(message)
localization.set_text(widget, message)  # when changing an existing label
```

`t()` returns a string carrying its English source and arguments. Qt must receive `i18n.render(message)`;
use the `label`/`button` helpers or explicit functions in `ui/localization.py` so an open widget can be
translated again. Cached module-level messages are safe with these helpers. Render before measuring or
eliding text, and recompute that shortened text after a language change.

For counts use whole plural messages. `.format()` retains the supplied count:

```python
message = i18n.n("Imported {count} control for {package}",
                 "Imported {count} controls for {package}", count).format(package=package)
```

Use `i18n.p("context", "English source")` when a word needs a different translation in a particular place,
for example a short page tab. `i18n.mark("English label")` marks text for extraction but returns an ordinary
English string; it is useful for data tables whose keys or values must stay stable. Translate that label
explicitly at its display site. `plural_forms()` marks the singular/plural pairs in the controller's count table.

Do not translate settings keys, page IDs, key codes, emulator arguments, paths, extensions, names entered
by a user or JSON fields. Keep combo data separate from its translated label. Do not bind a user's editable
text to a translation; placeholders and labels can change while their input stays as entered.

For a new text property, add an explicit binding. Do not patch Qt classes globally or rebuild a page merely
to update its language. Command search retains its action callbacks and also accepts English aliases.

## Updating catalogs

Install **GNU gettext** on your development machine, then run from the repository root:

```sh
python tools/translations.py extract
# Edit the .po file, review every fuzzy entry, and fill in all plural forms.
python tools/translations.py compile
python tools/translations.py check
QT_QPA_PLATFORM=offscreen python -m unittest discover tests
```

`extract` runs `xgettext` and merges existing translations with `msgmerge`. `compile` runs `msgfmt`.
`check` does not write project files: it compares the template with the current source, rejects missing,
fuzzy or empty translations and checks that the committed `.mo` matches the `.po`. The Python tests check
format fields and their specifications too, including Python number-grouping formats gettext may not check.
GNU gettext is only a contributor tool, not an application dependency or a release-workflow requirement.

Review layouts using the existing screenshot tool:

```sh
QT_QPA_PLATFORM=offscreen python tools/ui_shots.py build/ui-ru --language ru
QT_QPA_PLATFORM=offscreen python tools/ui_shots.py build/ui-ru-small --language ru --size 980x660
QT_QPA_PLATFORM=offscreen python tools/ui_shots.py build/ui-ru-glitch --language ru --theme glitch
```

Check all pages, long descriptions, tooltips, menus and dialogs in both languages and both themes. Try
EN → RU → EN while editing a field, selecting hardware, using command search and keeping an instance running.
Use shorter translations with a specific context where space is limited. Keep normal English wording intact.

## Adding another language

1. Copy the template into `LANG/LC_MESSAGES/androidbox.po`, set the language and correct gettext plural rules,
   and translate every entry. Compile and commit the `.mo` too.
2. Add the supported code to `i18n.use()` and an option with the language's native name in the single
   `InstancesPage` picker. Keep `system` as the default. Do not add a per-instance language preference.
3. Extend the catalog and plural tests for that language; verify fonts, text direction and layouts as needed.
   Do not advertise a language based on untranslated fallback text.

This contribution contains only localization and its checks. It does not change the app version, update
repository, installer behavior, release/signing workflows, CLI schema or Android settings. Independent fork
releases, if ever needed, require a separate decision about their update source and packaging.
