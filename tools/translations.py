"""Maintain gettext catalogs with GNU gettext (development only).

    python tools/translations.py extract   # update the template and merge existing translations
    python tools/translations.py compile   # validate and compile all catalogs
    python tools/translations.py check     # check coverage and committed binaries without writing files
"""
import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "androidbox" / "locales"
TEMPLATE = LOCALES / "androidbox.pot"


def run(command, *args):
    if not shutil.which(command):
        raise SystemExit(f"Install GNU gettext to use this command (missing {command}).")
    subprocess.run([command, *map(str, args)], cwd=ROOT, check=True)


def extract(destination):
    files = sorted(path.relative_to(ROOT) for path in (ROOT / "androidbox").rglob("*.py")
                   if "proto" not in path.parts)
    run("xgettext", "--language=Python", "--from-code=UTF-8", "--keyword=", "--keyword=t",
        "--keyword=mark", "--keyword=n:1,2", "--keyword=plural_forms:1,2", "--keyword=p:1c,2",
        "--no-wrap", "--package-name=Androidbox", "--copyright-holder=Wolklaw",
        "--output", destination, *files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("extract", "compile", "check"))
    command = parser.parse_args().command
    catalogs = sorted(LOCALES.glob("*/LC_MESSAGES/androidbox.po"))
    if command == "extract":
        extract(TEMPLATE)
        for catalog in catalogs:
            run("msgmerge", "--update", "--backup=none", "--no-wrap", catalog, TEMPLATE)
    elif command == "compile":
        for catalog in catalogs:
            run("msgfmt", "--check", "--check-format", "--output-file", catalog.with_suffix(".mo"), catalog)
    else:
        with tempfile.TemporaryDirectory(prefix="androidbox-catalogs-") as temporary:
            template = Path(temporary) / "androidbox.pot"
            extract(template)
            run("msgcmp", "--use-untranslated", TEMPLATE, template)
            run("msgcmp", "--use-untranslated", template, TEMPLATE)
            for index, catalog in enumerate(catalogs):
                run("msgcmp", catalog, template)
                compiled = Path(temporary) / f"{index}.mo"
                run("msgfmt", "--check", "--check-format", "--output-file", compiled, catalog)
                if compiled.read_bytes() != catalog.with_suffix(".mo").read_bytes():
                    raise SystemExit(f"{catalog.relative_to(ROOT)}: run the compile command and commit the .mo.")
        print(f"Checked {len(catalogs)} catalog(s): coverage, formats and compiled messages agree.")


if __name__ == "__main__":
    main()
