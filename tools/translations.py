"""Maintain gettext catalogs without requiring GNU gettext on the machine (development tool).

    python tools/translations.py extract   # update androidbox.pot and merge existing .po catalogs
    python tools/translations.py compile   # validate and compile all .po catalogs to .mo
    python tools/translations.py check     # verify template, format fields, .mo files and French coverage
    python tools/translations.py status    # show coverage and list untranslated strings per language
"""
import argparse
import ast
import gettext
import io
import re
import string
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "androidbox" / "locales"
TEMPLATE = LOCALES / "androidbox.pot"
FORMATTER = string.Formatter()

# Languages that must stay at 100% translation coverage (other catalogs get a grace period)
REQUIRED_COMPLETE = {"fr"}

DEFAULT_HEADERS = (
    ("Project-Id-Version", "Androidbox"),
    ("Report-Msgid-Bugs-To", "https://github.com/Wolklaw/Androidbox/issues"),
    ("MIME-Version", "1.0"),
    ("Content-Type", "text/plain; charset=UTF-8"),
    ("Content-Transfer-Encoding", "8bit"),
)


@dataclass
class Entry:
    msgid: str
    msgctxt: str | None = None
    msgid_plural: str | None = None
    msgstr: str = ""
    msgstr_plural: dict[int, str] = field(default_factory=dict)
    references: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    extracted_comments: list[str] = field(default_factory=list)

    @property
    def key(self):
        return (self.msgctxt, self.msgid)

    @property
    def is_plural(self):
        return self.msgid_plural is not None

    @property
    def is_fuzzy(self):
        return "fuzzy" in self.flags

    def is_translated(self):
        if self.is_fuzzy:
            return False
        if self.is_plural:
            return bool(self.msgstr_plural) and all(v != "" for v in self.msgstr_plural.values())
        return self.msgstr != ""


def po_escape(text):
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\t", "\\t")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )


def po_unescape(text):
    out = []
    i = 0
    n = len(text)
    escapes = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "a": "\a", "b": "\b", "f": "\f", "v": "\v"}
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def format_po_string(prefix, text):
    if "\n" not in text:
        return [f'{prefix} "{po_escape(text)}"']
    lines = [f'{prefix} ""']
    parts = text.split("\n")
    for idx, part in enumerate(parts):
        suffix = "\\n" if idx < len(parts) - 1 else ""
        if part or suffix:
            lines.append(f'"{po_escape(part)}{suffix}"')
    return lines


def parse_quoted(raw):
    raw = raw.strip()
    if not (raw.startswith('"') and raw.endswith('"')):
        raise ValueError(f"Expected quoted PO string, got: {raw!r}")
    return po_unescape(raw[1:-1])


def parse_po(path):
    """Parse a .po or .pot file into (header_entry, list_of_entries)."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    entries = []
    current = None
    active_field = None  # "msgctxt" | "msgid" | "msgid_plural" | "msgstr" | ("msgstr", idx)

    def flush():
        nonlocal current, active_field
        if current is not None:
            entries.append(current)
            current = None
            active_field = None

    def append_text(value):
        if active_field == "msgctxt":
            current.msgctxt = (current.msgctxt or "") + value
        elif active_field == "msgid":
            current.msgid += value
        elif active_field == "msgid_plural":
            current.msgid_plural = (current.msgid_plural or "") + value
        elif active_field == "msgstr":
            current.msgstr += value
        elif isinstance(active_field, tuple) and active_field[0] == "msgstr":
            idx = active_field[1]
            current.msgstr_plural[idx] = current.msgstr_plural.get(idx, "") + value

    for lineno, raw_line in enumerate(lines, 1):
        line = raw_line.strip()
        if not line:
            flush()
            continue
        if line.startswith("#~"):
            # Skip obsolete entries
            continue
        if line.startswith("#"):
            if current is None:
                current = Entry(msgid="")
            if line.startswith("#:"):
                current.references.extend(line[2:].split())
            elif line.startswith("#,"):
                current.flags.extend(f.strip() for f in line[2:].split(",") if f.strip())
            elif line.startswith("#."):
                current.extracted_comments.append(line[2:].strip())
            else:
                current.comments.append(line[1:].strip())
            continue
        if line.startswith('"'):
            if active_field is None:
                raise ValueError(f"{path}:{lineno}: unexpected continuation string")
            append_text(parse_quoted(line))
            continue
        match = re.match(r"^(msgctxt|msgid_plural|msgid|msgstr(?:\[(\d+)\])?)\s+(.*)$", line)
        if not match:
            raise ValueError(f"{path}:{lineno}: cannot parse line: {raw_line!r}")
        keyword, plural_idx, rest = match.group(1), match.group(2), match.group(3)
        value = parse_quoted(rest)
        if keyword == "msgctxt":
            if current is None or active_field not in (None,):
                flush()
                current = Entry(msgid="")
            current.msgctxt = value
            active_field = "msgctxt"
        elif keyword == "msgid":
            if current is not None and active_field not in (None, "msgctxt"):
                flush()
            if current is None:
                current = Entry(msgid="")
            current.msgid = value
            active_field = "msgid"
        elif keyword == "msgid_plural":
            current.msgid_plural = value
            active_field = "msgid_plural"
        elif plural_idx is not None:
            idx = int(plural_idx)
            current.msgstr_plural[idx] = value
            active_field = ("msgstr", idx)
        else:
            current.msgstr = value
            active_field = "msgstr"

    flush()
    header = None
    body = []
    for entry in entries:
        if entry.msgid == "" and entry.msgctxt is None and header is None:
            header = entry
        else:
            body.append(entry)
    return header, body


def write_po(path, header, entries):
    blocks = []
    header_lines = []
    for comment in header.comments:
        header_lines.append(f"# {comment}" if comment else "#")
    for flag in header.flags:
        pass
    if header.flags:
        header_lines.append(f"#, {', '.join(header.flags)}")
    header_lines.append('msgid ""')
    header_lines.extend(format_po_string("msgstr", header.msgstr))
    blocks.append("\n".join(header_lines))

    for entry in entries:
        el = []
        for comment in entry.comments:
            el.append(f"# {comment}" if comment else "#")
        for comment in entry.extracted_comments:
            el.append(f"#. {comment}")
        for ref in entry.references:
            el.append(f"#: {ref}")
        if entry.flags:
            el.append(f"#, {', '.join(entry.flags)}")
        if entry.msgctxt is not None:
            el.extend(format_po_string("msgctxt", entry.msgctxt))
        el.extend(format_po_string("msgid", entry.msgid))
        if entry.is_plural:
            el.extend(format_po_string("msgid_plural", entry.msgid_plural))
            indices = sorted(entry.msgstr_plural) if entry.msgstr_plural else [0, 1]
            for idx in indices:
                el.extend(format_po_string(f"msgstr[{idx}]", entry.msgstr_plural.get(idx, "")))
        else:
            el.extend(format_po_string("msgstr", entry.msgstr))
        blocks.append("\n".join(el))

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8", newline="\n")


def parse_header_fields(header_text):
    fields = {}
    for line in header_text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fields[k.strip()] = v.strip()
    return fields


def plural_count_from_header(header):
    if header is None:
        return 2
    fields = parse_header_fields(header.msgstr)
    match = re.search(r"nplurals\s*=\s*(\d+)", fields.get("Plural-Forms", ""))
    return int(match.group(1)) if match else 2


def compile_mo_bytes(header, entries):
    """Compile parsed PO entries to standard GNU gettext binary MO format (little-endian)."""
    messages = {}
    if header is not None:
        messages[b""] = header.msgstr.encode("utf-8")
    for entry in entries:
        if entry.is_fuzzy:
            continue
        if entry.is_plural:
            if not entry.msgstr_plural or any(v == "" for v in entry.msgstr_plural.values()):
                continue
            orig = f"{entry.msgid}\x00{entry.msgid_plural}"
            trans = "\x00".join(entry.msgstr_plural[i] for i in sorted(entry.msgstr_plural))
        else:
            if entry.msgstr == "":
                continue
            orig = entry.msgid
            trans = entry.msgstr
        if entry.msgctxt is not None:
            orig = f"{entry.msgctxt}\x04{orig}"
        messages[orig.encode("utf-8")] = trans.encode("utf-8")

    keys = sorted(messages)
    offsets = []
    ids = b""
    strs = b""
    for key in keys:
        val = messages[key]
        offsets.append((len(ids), len(key), len(strs), len(val)))
        ids += key + b"\x00"
        strs += val + b"\x00"

    keystart = 7 * 4 + 16 * len(keys)
    valuestart = keystart + len(ids)
    koffsets = []
    voffsets = []
    for o1, l1, o2, l2 in offsets:
        koffsets.extend((l1, o1 + keystart))
        voffsets.extend((l2, o2 + valuestart))

    out = io.BytesIO()
    out.write(struct.pack("<Iiiiiii", 0x950412DE, 0, len(keys), 7 * 4, 7 * 4 + 8 * len(keys), 0, 0))
    if koffsets:
        out.write(struct.pack(f"<{len(koffsets)}i", *koffsets))
        out.write(struct.pack(f"<{len(voffsets)}i", *voffsets))
    out.write(ids)
    out.write(strs)
    return out.getvalue()


def _string_value(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _string_value(node.left)
        right = _string_value(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _has_python_brace_format(*texts):
    for text in texts:
        if not text:
            continue
        try:
            fields = [field_name for _, field_name, _, _ in FORMATTER.parse(text) if field_name is not None]
        except ValueError:
            continue
        if fields:
            return True
    return False


def format_fields(text):
    """Return sorted set of format field names used in a Python format string."""
    fields = set()
    for _, field_name, format_spec, conversion in FORMATTER.parse(text):
        if field_name is not None:
            fields.add(field_name)
    return fields


def _source_files():
    return sorted(
        path for path in (ROOT / "androidbox").rglob("*.py")
        if "proto" not in path.parts and "__pycache__" not in path.parts
    )


def extract_from_source():
    """Walk all source files under androidbox/ and return (entries, errors)."""
    found = {}  # (msgctxt, msgid) -> Entry
    errors = []

    def record(rel_path, lineno, msgctxt, msgid, msgid_plural=None):
        key = (msgctxt, msgid)
        ref = f"{rel_path}:{lineno}"
        entry = found.get(key)
        if entry is None:
            flags = ["python-brace-format"] if _has_python_brace_format(msgid, msgid_plural) else []
            found[key] = Entry(
                msgid=msgid,
                msgctxt=msgctxt,
                msgid_plural=msgid_plural,
                references=[ref],
                flags=flags,
            )
            return
        if msgid_plural is not None:
            if entry.msgid_plural is None:
                entry.msgid_plural = msgid_plural
            elif entry.msgid_plural != msgid_plural:
                errors.append(f"{ref}: conflicting plural for {msgid!r}: {entry.msgid_plural!r} vs {msgid_plural!r}")
        if ref not in entry.references:
            entry.references.append(ref)
        if "python-brace-format" not in entry.flags and _has_python_brace_format(msgid, msgid_plural):
            entry.flags.append("python-brace-format")

    for path in _source_files():
        rel = path.relative_to(ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute) and func.attr in ("_", "N_", "ngettext", "pgettext", "npgettext"):
                if isinstance(func.value, ast.Name) and func.value.id == "i18n":
                    name = func.attr
                else:
                    continue
            else:
                continue

            if name in ("_", "N_") and len(node.args) == 1:
                if isinstance(node.args[0], ast.JoinedStr):
                    errors.append(f"{rel}:{node.lineno}: f-string inside {name}() is forbidden; use .format()")
                    continue
                msg = _string_value(node.args[0])
                if msg is not None and msg != "":
                    record(rel, node.lineno, None, msg)
            elif name == "ngettext" and len(node.args) >= 2:
                if isinstance(node.args[0], ast.JoinedStr) or isinstance(node.args[1], ast.JoinedStr):
                    errors.append(f"{rel}:{node.lineno}: f-string inside ngettext() is forbidden; use .format()")
                    continue
                singular = _string_value(node.args[0])
                plural = _string_value(node.args[1])
                if singular is not None and plural is not None:
                    record(rel, node.lineno, None, singular, plural)
            elif name == "pgettext" and len(node.args) == 2:
                ctx = _string_value(node.args[0])
                msg = _string_value(node.args[1])
                if ctx is not None and msg is not None and msg != "":
                    record(rel, node.lineno, ctx, msg)
            elif name == "npgettext" and len(node.args) >= 3:
                ctx = _string_value(node.args[0])
                singular = _string_value(node.args[1])
                plural = _string_value(node.args[2])
                if ctx is not None and singular is not None and plural is not None:
                    record(rel, node.lineno, ctx, singular, plural)

    entries = sorted(found.values(), key=lambda e: (e.references[0], e.msgctxt or "", e.msgid))
    return entries, errors


def make_pot_header():
    text = "\n".join(f"{k}: {v}" for k, v in DEFAULT_HEADERS) + "\n"
    return Entry(
        msgid="",
        msgstr=text,
        comments=["Androidbox GUI translation template.", "Copyright (C) Wolklaw"],
        flags=["fuzzy"],
    )


def merge_entries(existing_header, existing_entries, template_entries, lang):
    by_key = {entry.key: entry for entry in existing_entries}
    nplurals = plural_count_from_header(existing_header)
    merged = []
    for tmpl in template_entries:
        old = by_key.get(tmpl.key)
        flags = list(tmpl.flags)
        if old is not None and old.is_fuzzy and "fuzzy" not in flags:
            flags.append("fuzzy")
        if tmpl.is_plural:
            if old is not None and old.is_plural:
                msgstr_plural = {i: old.msgstr_plural.get(i, "") for i in range(nplurals)}
            else:
                msgstr_plural = {i: "" for i in range(nplurals)}
            merged.append(Entry(
                msgid=tmpl.msgid,
                msgctxt=tmpl.msgctxt,
                msgid_plural=tmpl.msgid_plural,
                msgstr_plural=msgstr_plural,
                references=list(tmpl.references),
                flags=flags,
                comments=list(old.comments) if old else [],
            ))
        else:
            merged.append(Entry(
                msgid=tmpl.msgid,
                msgctxt=tmpl.msgctxt,
                msgstr=old.msgstr if old and not old.is_plural else "",
                references=list(tmpl.references),
                flags=flags,
                comments=list(old.comments) if old else [],
            ))
    if existing_header is None:
        header_text = "\n".join([
            *(f"{k}: {v}" for k, v in DEFAULT_HEADERS),
            f"Language: {lang}",
            "Plural-Forms: nplurals=2; plural=(n != 1);",
        ]) + "\n"
        existing_header = Entry(msgid="", msgstr=header_text)
    return existing_header, merged


def catalog_paths():
    return sorted(LOCALES.glob("*/LC_MESSAGES/androidbox.po"))


def validate_catalog(path, template_keys=None):
    """Validate one catalog. Returns (errors, warnings, stats)."""
    errors = []
    warnings = []
    lang = path.parent.parent.name
    header, entries = parse_po(path)
    nplurals = plural_count_from_header(header)
    untranslated = []
    fuzzy = []

    for entry in entries:
        if entry.is_fuzzy:
            fuzzy.append(entry.msgid)
        if not entry.is_translated():
            untranslated.append(entry.msgid)
            continue
        expected = format_fields(entry.msgid)
        if entry.is_plural:
            expected_plural = format_fields(entry.msgid_plural)
            allowed = expected | expected_plural
            if len(entry.msgstr_plural) != nplurals:
                errors.append(f"{lang}: plural count mismatch for {entry.msgid!r} "
                              f"(got {len(entry.msgstr_plural)}, expected {nplurals})")
            for idx, text in sorted(entry.msgstr_plural.items()):
                try:
                    actual = format_fields(text)
                except ValueError as exc:
                    errors.append(f"{lang}: invalid format string in msgstr[{idx}] for {entry.msgid!r}: {exc}")
                    continue
                if not actual.issubset(allowed):
                    errors.append(f"{lang}: format fields mismatch in msgstr[{idx}] for {entry.msgid!r}: "
                                  f"expected subset of {sorted(allowed)}, got {sorted(actual)}")
        else:
            try:
                actual = format_fields(entry.msgstr)
            except ValueError as exc:
                errors.append(f"{lang}: invalid format string for {entry.msgid!r}: {exc}")
                continue
            if actual != expected:
                errors.append(f"{lang}: format fields mismatch for {entry.msgid!r}: "
                              f"expected {sorted(expected)}, got {sorted(actual)}")

    if template_keys is not None:
        cat_keys = {entry.key for entry in entries}
        missing = template_keys - cat_keys
        if missing:
            sample = ", ".join(repr(k[1]) for k in sorted(missing, key=lambda x: x[1])[:5])
            msg = f"{lang}: missing {len(missing)} catalog entry(ies) from template ({sample})"
            if lang in REQUIRED_COMPLETE:
                errors.append(msg)
            else:
                warnings.append(msg)

    if untranslated or fuzzy:
        if lang in REQUIRED_COMPLETE:
            if untranslated:
                errors.append(f"{lang}: {len(untranslated)} untranslated string(s): "
                              + ", ".join(repr(s) for s in untranslated[:5]))
            if fuzzy:
                errors.append(f"{lang}: {len(fuzzy)} fuzzy string(s): "
                              + ", ".join(repr(s) for s in fuzzy[:5]))
        else:
            if untranslated:
                warnings.append(f"{lang}: {len(untranslated)} untranslated string(s) (grace period)")

    # Verify compiled .mo exists and matches .po
    mo_path = path.with_suffix(".mo")
    expected_mo = compile_mo_bytes(header, entries)
    if not mo_path.is_file():
        errors.append(f"{lang}: missing compiled {mo_path.relative_to(ROOT).as_posix()}")
    elif mo_path.read_bytes() != expected_mo:
        errors.append(f"{lang}: {mo_path.relative_to(ROOT).as_posix()} is out of date; run compile")
    else:
        # Confirm stdlib gettext loads it cleanly
        try:
            gettext.GNUTranslations(io.BytesIO(expected_mo))
        except Exception as exc:
            errors.append(f"{lang}: stdlib gettext failed to load .mo: {exc}")

    stats = {
        "lang": lang,
        "total": len(entries),
        "translated": len(entries) - len(untranslated),
        "untranslated": untranslated,
        "fuzzy": fuzzy,
    }
    return errors, warnings, stats


def cmd_extract():
    entries, errors = extract_from_source()
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    write_po(TEMPLATE, make_pot_header(), entries)
    print(f"Extracted {len(entries)} string(s) to {TEMPLATE.relative_to(ROOT).as_posix()}")
    for path in catalog_paths():
        lang = path.parent.parent.name
        header, existing = parse_po(path)
        header, merged = merge_entries(header, existing, entries, lang)
        write_po(path, header, merged)
        missing = sum(1 for e in merged if not e.is_translated())
        print(f"Merged {path.relative_to(ROOT).as_posix()} ({len(merged) - missing}/{len(merged)} translated)")
    return 0


def cmd_compile():
    catalogs = catalog_paths()
    if not catalogs:
        print("No catalogs found.")
        return 0
    errors = []
    for path in catalogs:
        lang = path.parent.parent.name
        header, entries = parse_po(path)
        mo_bytes = compile_mo_bytes(header, entries)
        # Validate with stdlib gettext before writing
        gettext.GNUTranslations(io.BytesIO(mo_bytes))
        mo_path = path.with_suffix(".mo")
        mo_path.write_bytes(mo_bytes)
        cat_errors, _, _ = validate_catalog(path)
        errors.extend(cat_errors)
        print(f"Compiled {mo_path.relative_to(ROOT).as_posix()} ({len(mo_bytes)} bytes)")
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    return 0


def cmd_check():
    entries, errors = extract_from_source()
    if not TEMPLATE.is_file():
        errors.append(f"Missing template: {TEMPLATE.relative_to(ROOT).as_posix()}")
        template_keys = {e.key for e in entries}
    else:
        _, tmpl_entries = parse_po(TEMPLATE)
        template_keys = {e.key for e in tmpl_entries}
        source_keys = {e.key for e in entries}
        missing_in_pot = source_keys - template_keys
        stale_in_pot = template_keys - source_keys
        if missing_in_pot:
            sample = ", ".join(repr(k[1]) for k in sorted(missing_in_pot, key=lambda x: x[1])[:5])
            errors.append(f"Template is missing {len(missing_in_pot)} string(s) from source ({sample}); run extract")
        if stale_in_pot:
            sample = ", ".join(repr(k[1]) for k in sorted(stale_in_pot, key=lambda x: x[1])[:5])
            errors.append(f"Template has {len(stale_in_pot)} stale string(s) ({sample}); run extract")

    warnings = []
    catalogs = catalog_paths()
    for path in catalogs:
        cat_errors, cat_warnings, _ = validate_catalog(path, template_keys)
        errors.extend(cat_errors)
        warnings.extend(cat_warnings)

    for warn in warnings:
        print(f"WARNING: {warn}")
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"Checked {len(catalogs)} catalog(s) and {len(entries)} source string(s): OK.")
    return 0


def cmd_status():
    source_entries, source_errors = extract_from_source()
    for err in source_errors:
        print(f"ERROR: {err}", file=sys.stderr)
    source_keys = {e.key for e in source_entries}
    catalogs = catalog_paths()
    if not catalogs:
        print("No catalogs found.")
        return 0
    for path in catalogs:
        lang = path.parent.parent.name
        _, entries = parse_po(path)
        by_key = {e.key: e for e in entries}
        missing = []
        fuzzy = []
        for src in source_entries:
            ent = by_key.get(src.key)
            if ent is None or not ent.is_translated():
                if ent is not None and ent.is_fuzzy:
                    fuzzy.append(src.msgid)
                else:
                    missing.append(src.msgid)
        total = len(source_keys)
        done = total - len(missing) - len(fuzzy)
        pct = (done * 100.0 / total) if total else 100.0
        print(f"{lang}: {done}/{total} translated ({pct:.1f}%)")
        for s in missing:
            print(f"  [untranslated] {s}")
        for s in fuzzy:
            print(f"  [fuzzy] {s}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("extract", "compile", "check", "status"))
    command = parser.parse_args().command
    handlers = {"extract": cmd_extract, "compile": cmd_compile, "check": cmd_check, "status": cmd_status}
    sys.exit(handlers[command]())


if __name__ == "__main__":
    main()
