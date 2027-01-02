#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Translate Toolkit readers by name, for files whose extension doesn't say.

Translate Toolkit picks a reader by file extension, and doesn't know .json
or knows it as something else. A block's format names the reader instead.
A monolingual file (Android, PHP, plain JSON) holds no English, and is
paired with its template first.
"""

import codecs
import csv
import datetime
import functools
import gettext
import importlib
import inspect
import io
import os
import re
import struct

from lxml import etree
from translate.lang.data import cldr_plural_categories
from translate.misc.multistring import multistring
from translate.storage import factory, mo, po, poheader, tmx, xliff, xliff2
from translate.storage.base import TranslationStore, TranslationUnit

from amagama.updater import aresource_compat  # noqa: F401 - patches the Android reader
from amagama.updater import arb_compat  # noqa: F401 - patches ARB's null keys
from amagama.updater import dtd_compat  # noqa: F401 - patches DTD character references
from amagama.updater import php_compat  # noqa: F401 - patches PHP's string escapes
from amagama.updater import ts_compat  # noqa: F401 - patches TS plurals with no forms
from amagama.updater import jsmodule  # noqa: F401 - read by name below, frozen in fuzzing

FORMATS = {
    "po": ("translate.storage.po", "pofile", {}),
    "mo": ("translate.storage.mo", "mofile", {}),
    "ts": ("translate.storage.ts2", "tsfile", {}),
    "tmx": ("translate.storage.tmx", "tmxfile", {}),
    "tbx": ("translate.storage.tbx", "tbxfile", {}),
    "xliff": ("translate.storage.xliff", "xlifffile", {}),
    "csv": ("translate.storage.csvl10n", "csvfile", {}),
    "nextcloud-json": ("translate.storage.jsonl10n", "NextcloudJsonFile", {}),
}

# Translate Toolkit stops reading YAML at 20,000 strings, against aliases
# expanding without end; these still stop that, past any real locale file.
YAML_LIMITS = {"max_yaml_units": 500_000, "max_yaml_nodes": 5_000_000}

# These hold one language each, keyed by id, and need their English template.
MONOLINGUAL = {
    "android": ("translate.storage.aresource", "AndroidResourceFile", {}),
    # Compose Multiplatform's Android-style resources, under composeResources/.
    "compose": ("translate.storage.aresource", "CMPResourceFile", {}),
    "php": ("translate.storage.php", "phpfile", {}),
    "laravel": ("translate.storage.php", "LaravelPHPFile", {}),
    # Java's traditional ISO-8859-1 (non-Latin text as \u escapes).
    "properties": ("translate.storage.properties", "propfile", {}),
    "properties-utf8": ("translate.storage.properties", "propfile", {"personality": "java-utf8"}),
    "properties-utf16": ("translate.storage.properties", "propfile", {"personality": "java-utf16"}),
    "joomla-ini": ("translate.storage.properties", "propfile", {"personality": "joomla"}),
    "json": ("translate.storage.jsonl10n", "JsonFile", {}),
    # Flutter's Application Resource Bundles, and WebExtensions' messages.json.
    "arb": ("translate.storage.jsonl10n", "ARBJsonFile", {}),
    "webextension": ("translate.storage.jsonl10n", "WebExtensionJsonFile", {}),
    "resx": ("translate.storage.resx", "RESXFile", {}),
    # PO keyed by id: each msgid an id, the English the template's msgstr.
    "po-mono": ("translate.storage.po", "pofile", {}),
    "fluent": ("translate.storage.fluent", "FluentFile", {}),
    "yaml": ("translate.storage.yaml", "YAMLFile", YAML_LIMITS),
    # Rails' locale files: each under its language's key, left out of ids.
    "ruby-yaml": ("translate.storage.yaml", "RubyYAMLFile", YAML_LIMITS),
    # XWiki's ISO-8859-1 properties, and its wiki pages holding them.
    "xwiki-properties": ("translate.storage.properties", "xwikifile", {}),
    "xwiki-page": ("translate.storage.properties", "XWikiPageProperties", {}),
    "dtd": ("translate.storage.dtd", "dtdfile", {}),
    # Apple's .strings, in UTF-16 or UTF-8: read as UTF-8 once decoded.
    "strings": ("translate.storage.properties", "stringsutf8file", {}),
    # Symfony's: each <source> is the message's id, the English is the
    # template's <target>.
    "xliff-monolingual": ("translate.storage.xliff", "xlifffile", {}),
    # TypeScript and JavaScript modules exporting an object of messages,
    # read as JSON is (#3845).
    "js-module": ("amagama.updater.jsmodule", "JSModuleFile", {}),
}


# Chromium's .xtb translations, joined with their .grd English by grit id.
CHROMIUM = "xtb"

# A PO file bigger than this is read in pieces of about this size, since a
# reader holds the whole file (a 161 MB compendium takes 2.8 GB, an 8 MB
# piece about 180 MB, a 1 MB one 25 MB).
PIECE_SIZE = 1024 * 1024
# TMX takes far more memory per byte (8 MB of it takes 0.5 GB).
TMX_PIECE_SIZE = 1024 * 1024
# XLIFF takes about as much as TMX.
XLIFF_PIECE_SIZE = 1024 * 1024


def check_format(name):
    if name not in FORMATS and name not in MONOLINGUAL and name != CHROMIUM:
        raise ValueError("format must be one of %s"
                         % ", ".join(sorted(list(FORMATS) + list(MONOLINGUAL) + [CHROMIUM])))


def is_monolingual(name):
    """Whether files of this format need their English template."""
    return name in MONOLINGUAL or name == CHROMIUM


CSV_COLUMNS = ("source", "target", "location", "")


# XLIFF 1.2 target states, XLIFF 2.0 segment states (initial, translated,
# reviewed, final), and "none" for a target without one.
XLIFF_STATES = (
    "none", "new", "needs-translation", "needs-adaptation", "needs-l10n",
    "needs-review-translation", "needs-review-adaptation", "needs-review-l10n",
    "translated", "final", "signed-off", "initial", "reviewed",
)


def check_xliff_states(format, states):
    if states is None:
        return
    if format not in (None, "xliff"):
        raise ValueError("xliff_states is for XLIFF files only")
    if not isinstance(states, list) or not states or not all(
            isinstance(state, str) and (state in XLIFF_STATES or state.startswith("x-"))
            for state in states):
        raise ValueError("xliff_states must list XLIFF states (%s) or x- ones"
                         % ", ".join(XLIFF_STATES))


def _accepted_xliff(store, states):
    """The units approved, or whose state is in states: in XLIFF 1.2 their
    target's, in XLIFF 2.0 their segment's."""
    accepted = TranslationStore()
    accepted.filename = store.filename
    for unit in store.units:
        target = unit.xmlelement.find(unit.namespaced("target"))
        if not unit.target or target is None:
            continue
        holder = unit.xmlelement if _is_xliff2(store) else target
        if unit.isapproved() or (holder.get("state") or "none") in states:
            plain = TranslationUnit(unit.source)
            plain.target = unit.target
            accepted.addunit(plain)
    return accepted


def check_csv_options(format, columns, header_row):
    if columns is None and header_row is None:
        return
    if format != "csv":
        raise ValueError("columns and header_row are for format csv only")
    if columns is not None and (not isinstance(columns, list) or not all(
            column in CSV_COLUMNS for column in columns)
            or "source" not in columns or "target" not in columns):
        raise ValueError('columns must list "source", "target" and optionally '
                         '"location", with "" for columns to ignore')
    if header_row is not None and not isinstance(header_row, bool) and (
            not isinstance(header_row, str) or not header_row.strip()):
        raise ValueError("header_row must be true, false or the first cell of the header row")
    if header_row and columns is None:
        raise ValueError("header_row needs columns")


# gettext's domain directive, which msgcat keeps when merging files; the
# Translate Toolkit's PO parser rejects it, and amaGama keeps no domains.
_PO_DOMAIN = re.compile(rb'^domain[ \t]+"[^"\n]*"[ \t]*\r?\n', re.MULTILINE)


_PO_CHARSET = re.compile(rb"charset=([A-Za-z0-9._:-]+)")


def _po_entries(lines):
    """The entries of a PO file's lines, split at the blank lines between them,
    and where a comment, msgctxt or msgid follows a msgstr."""
    entry, translated = [], False
    for line in lines:
        # An obsolete entry's lines are its keywords behind "#~".
        keyword = line[2:].lstrip() if line.startswith(b"#~") else line
        comment = line.startswith(b"#") and not keyword.startswith((b"msg", b'"'))
        if translated and (comment or keyword.startswith((b"msgctxt", b"msgid"))):
            yield entry
            entry, translated = [], False
        if line.strip():
            entry.append(line)
            translated = translated or keyword.startswith(b"msgstr")
        elif entry:
            yield entry
            entry, translated = [], False
    if entry:
        yield entry


def _newline(entry):
    """The line ending of entry's lines."""
    return b"\r\n" if entry[0].endswith(b"\r\n") else b"\n"


def _decodes(line, charset):
    try:
        line.decode(charset)
    except UnicodeDecodeError:
        return False
    return True


def _decodable(data):
    """data without what its header's charset can't decode, and the number of
    entries left out.

    msgcat merges files without converting them, so a file can hold text in
    another charset, often translators' names in comments. Comment lines
    that don't decode are dropped, as comments aren't imported; an entry
    whose text doesn't decode is left out. Nothing is decoded by guess.
    """
    entries = list(_po_entries(data.splitlines(keepends=True)))
    header = entries[0] if entries and _is_header(entries[0]) else []
    match = _PO_CHARSET.search(b"".join(header))
    try:
        charset = codecs.lookup(match.group(1).decode("ascii")).name if match else "utf-8"
    except LookupError:
        charset = "utf-8"
    kept, dropped = [], 0
    for entry in entries:
        lines = [line for line in entry
                 if not line.startswith(b"#") or _decodes(line, charset)]
        if entry is header or all(_decodes(line, charset) for line in lines):
            kept.append(b"".join(lines) + _newline(entry))
        else:
            dropped += 1
    return b"".join(kept), dropped


def _without_obsolete(data):
    """data without its obsolete lines, and the entries left with only comments.

    Obsolete entries aren't imported, and Translate Toolkit reads one that
    stops short into the next entry.
    """
    kept = []
    for entry in _po_entries(data.splitlines(keepends=True)):
        lines = [line for line in entry if not line.startswith(b"#~")]
        if len(lines) == len(entry) or not all(line.startswith(b"#") for line in lines):
            kept.append(b"".join(lines) + _newline(entry))
    return b"".join(kept)


# A plain msgstr keyword: any whitespace, or none, before its string.
_PLAIN_MSGSTR = re.compile(rb'msgstr[ \t]*"')
_EMPTY_MSGID = re.compile(rb'msgid[ \t]+""')
# A keyword alone on its line, its string beginning the next, as gettext
# allows; Translate Toolkit takes it for an unterminated string (#4237).
_KEYWORD_LINE = re.compile(rb'^((?:msgctxt|msgid|msgid_plural|msgstr(?:\[\d+\])?)[ \t]*)\r?\n(?=[ \t]*")',
                           re.MULTILINE)


def _indexed_plurals(data):
    """data with a plural entry's plain msgstr as its msgstr[0].

    Crowdin writes a language of one plural form that way; Translate Toolkit
    fails on the whole file (pocommon's set_state_n(), #4176), where gettext
    reads it as the one form.
    """
    kept = []
    for entry in _po_entries(data.splitlines(keepends=True)):
        if any(line.startswith(b"msgid_plural") for line in entry) and \
                not any(line.startswith(b"msgstr[") for line in entry):
            entry = [b"msgstr[0]" + line[len(b"msgstr"):] if _PLAIN_MSGSTR.match(line)
                     else line for line in entry]
        kept.append(b"".join(entry) + _newline(entry))
    return b"".join(kept)


# Charsets, as codecs names them, a PO header may name that a file written as
# UTF-8 often claims by mistake (#4186).
_LATIN = {"iso8859-1", "iso8859-15", "cp1252"}
_MULTIBYTE = re.compile(rb"[\xc2-\xf4][\x80-\xbf]")


def _latin_charset(data):
    """The span of data's PO header's charset if it names a Latin-1 one, or
    None: only the header entry is looked in."""
    entry = next(_po_entries(data.splitlines(keepends=True)), None)
    if not entry or not _is_header(entry):
        return None
    start = data.find(entry[0])
    header = b"".join(entry)
    match = _PO_CHARSET.search(header)
    if not match:
        return None
    try:
        name = codecs.lookup(match.group(1).decode("ascii")).name
    except (LookupError, UnicodeDecodeError):
        return None
    return (start + match.start(1), start + match.end(1)) if name in _LATIN else None


def utf8_written(chunks):
    """Whether chunks of bytes are valid UTF-8 with multibyte characters: a
    file written as UTF-8. A genuine Latin-1 file is almost never valid
    UTF-8 with such sequences."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    multibyte, last = False, b""
    try:
        for chunk in chunks:
            decoder.decode(chunk)
            multibyte = multibyte or bool(_MULTIBYTE.search(last[-1:] + chunk))
            last = chunk
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return multibyte


def _utf8_as_declared(data, utf8=None):
    """data with its header's Latin-1 charset named UTF-8 when the file is
    written as UTF-8 (utf8, decided for the whole file, else
    utf8_written(data)): read as its header says, it would be mojibake
    (tÅ¡a for tša)."""
    span = _latin_charset(data)
    if span is None or not (utf8_written([data]) if utf8 is None else utf8):
        return data
    return data[:span[0]] + b"UTF-8" + data[span[1]:]


def _read_po(path, data, utf8=None):
    """The PO file's store; undecodable counts the entries left out."""
    # Translate Toolkit splits lines on the first msgid's ending only.
    data = _PO_DOMAIN.sub(b"", data).replace(b"\r\n", b"\n")
    data = _KEYWORD_LINE.sub(rb"\1 ", data)
    if b"#~" in data:
        data = _without_obsolete(data)
    if b"msgid_plural" in data:
        data = _indexed_plurals(data)
    data = _utf8_as_declared(data, utf8)
    store = po.pofile()
    store.filename = path
    store.undecodable = 0
    try:
        store.parse(data)
    except UnicodeDecodeError:
        data, store.undecodable = _decodable(data)
        undecodable = store.undecodable
        store = po.pofile()
        store.filename = path
        store.undecodable = undecodable
        store.parse(data)
    return store


# A message id that is a key, not English: words joined by dots, colons or
# underscores, with no spaces (worldedit.selection.cuboid.primary,
# start_button). Hyphens alone join English words (Double-click).
_KEY = re.compile(r"[A-Za-z][A-Za-z0-9-]*(?:[._:][A-Za-z0-9-]+)+")
# A PO file is keyed by id when this share of its translated messages (and
# at least KEYED_LEAST of them) have keys for msgids.
KEYED_SHARE = 0.8
KEYED_LEAST = 5


def _messages(store):
    return [unit for unit in store.units if not unit.isheader() and unit.source]


def keyed(store):
    """Whether a PO store's msgids are keys rather than English: PO keyed by
    id (po-mono), read as ordinary PO. Only translated messages count (not
    fuzzy ones, which aren't imported), and a key translated as itself is a
    name kept as it is (a file name, an option), not an id: its
    "translation" is no English."""
    translated = [unit for unit in _messages(store) if unit.istranslated()]
    keys = sum(1 for unit in translated
               if _KEY.fullmatch(str(unit.source)) and str(unit.target) != str(unit.source))
    return len(translated) >= KEYED_LEAST and keys >= KEYED_SHARE * len(translated)


def keyed_template(path, data):
    """Whether PO data is the English of PO keyed by id: keys for msgids
    (keyed()) and the English in most msgstrs."""
    store = _read_po(path, data)
    messages = _messages(store)
    return keyed(store) and sum(1 for unit in messages if unit.target) >= KEYED_SHARE * len(messages)


@functools.cache
def _php_parser(make_parser):
    parser = make_parser()
    return parser, [production.callable for production in parser.productions]


def _yaml_text(flatten):
    """YAMLFile._flatten, leaving out numbers, booleans, dates and binary
    values: it fails the whole file for most of them."""
    def text_only(self, data, *args, **kwargs):
        if isinstance(data, (int, float, datetime.date, bytes)):
            return iter(())
        return flatten(self, data, *args, **kwargs)
    return text_only


def _yaml_plurals(parse_dict):
    """RubyYAMLFile._parse_dict, leaving out a plural whose forms aren't all
    text: it makes the plural of them directly, which fails the whole file."""
    def text_plurals(self, data, prev):
        if data and all(key in cldr_plural_categories for key in data) and \
                not all(value is None or isinstance(value, str) for value in data.values()):
            return iter(())
        return parse_dict(self, data, prev)
    return text_plurals


def _fluent_first(parse):
    """FluentFile.parse, keeping a message or term's first definition, as
    Fluent's runtime does, instead of refusing the file for a later one. Only
    a file refused for that is parsed again."""
    def first_only(self, fluentsrc):
        try:
            return parse(self, fluentsrc)
        except ValueError as e:
            if "has the same id as a previous entry" not in str(e):
                raise
        from fluent.syntax import FluentSerializer, ast
        from fluent.syntax import parse as fluent_parse
        resource = fluent_parse(fluentsrc.decode("utf-8"))
        seen, kept = set(), []
        for entry in resource.body:
            if isinstance(entry, (ast.Message, ast.Term)):
                key = ("-" if isinstance(entry, ast.Term) else "") + entry.id.name
                if key in seen:
                    continue
                seen.add(key)
            kept.append(entry)
        resource.body = kept
        # The units the refused parse added go; junk stays, to be refused.
        self.units = []
        return parse(self, FluentSerializer(with_junk=True).serialize(resource).encode("utf-8"))
    return first_only


def _reader(module):
    """The reader module, with translate's PHP parser built once per process,
    its YAML reader taking only text, and its Fluent reader keeping a message's
    first definition.

    The PHP reader builds a parser for each file, and phply rebuilds its
    tables each time it can't save them (a read-only site-packages): about
    2 seconds a file. The reader wraps the parser's productions on each use,
    so they're restored first.
    """
    module = importlib.import_module(module)
    if module.__name__ == "translate.storage.fluent" and not hasattr(module, "_amagama_first"):
        module.FluentFile.parse = module._amagama_first = _fluent_first(module.FluentFile.parse)
    if module.__name__ == "translate.storage.yaml" and not hasattr(module, "_amagama_text"):
        module.YAMLFile._flatten = module._amagama_text = _yaml_text(module.YAMLFile._flatten)
        module.RubyYAMLFile._parse_dict = _yaml_plurals(module.RubyYAMLFile._parse_dict)
    if module.__name__ == "translate.storage.php" and not hasattr(module, "_amagama_parser"):
        make_parser = module.make_parser

        def parser():
            parser, callables = _php_parser(make_parser)
            for production, callable in zip(parser.productions, callables):
                production.callable = callable
            return parser
        module.make_parser = module._amagama_parser = parser
    return module


def _taken(reader, kwargs):
    """kwargs, less the YAML limits a Translate Toolkit before 3.20.2 hasn't:
    those reader's __init__ doesn't name, nor its parents' it passes **kwargs
    on to (3.21.0's RubyYAMLFile passes them on to YAMLFile)."""
    parameters = set()
    for cls in reader.__mro__:
        init = vars(cls).get("__init__")
        if init is None:
            continue
        try:
            signature = inspect.signature(init)
        except (TypeError, ValueError):
            break
        parameters.update(signature.parameters)
        # Only one taking **kwargs passes them on to its parent's.
        if not any(p.kind is p.VAR_KEYWORD for p in signature.parameters.values()):
            break
    return {key: value for key, value in kwargs.items()
            if key not in YAML_LIMITS or key in parameters}


def open_store(path, format=None, columns=None, header_row=False, xliff_states=None):
    """Read path with the named reader, or the one its extension picks.

    For CSV, columns names each column, and header_row drops the first row,
    or as text everything up to the row it begins.
    For XLIFF, xliff_states lists the target states that count as translated.
    """
    if format == "csv" and columns:
        return _read_csv(path, columns, header_row)
    if format in ("xliff", "xliff-monolingual") or format is None and path.endswith((".xlf",
                                                                                       ".xliff")):
        with open(path, "rb") as f:
            store = _read_xliff(path, f.read())
    elif format in ("po", "po-mono") or format is None and path.endswith(".po"):
        with open(path, "rb") as f:
            store = _read_po(path, f.read())
    elif format == "strings":
        with open(path, "rb") as f:
            store = _read_strings(path, f.read())
    elif format == "mo" or format is None and path.endswith(".mo"):
        with open(path, "rb") as f:
            store = _read_mo(path, f.read())
    elif format is None:
        try:
            store = factory.getobject(path)
        except ValueError:
            # Translate Toolkit takes any XLIFF it finds by its content to
            # be 1.2, and refuses 2.0 (#3979).
            with open(path, "rb") as f:
                data = f.read()
            if _xliff_version(data) != 2:
                raise
            store = _read_xliff(path, data)
    else:
        module, name, kwargs = FORMATS.get(format) or MONOLINGUAL[format]
        reader = getattr(_reader(module), name)
        store = reader(**_taken(reader, kwargs))
        store.filename = path
        with open(path, "rb") as f:
            # Not store_class(f): NextcloudJsonFile then fails on _metadata.
            store.parse(f.read())
    if xliff_states and _is_xliff(store):
        return _accepted_xliff(store, xliff_states)
    if format == "nextcloud-json":
        return _nextcloud_singulars(store)
    return store


def _read_mo(path, data):
    """An MO file's store: Translate Toolkit's, or for a revision it refuses
    (1.1, with system-dependent strings, #4175) its plain strings read here."""
    store = mo.mofile()
    store.filename = path
    try:
        store.parse(data)
        return store
    except Exception as e:
        if "version" not in str(e).lower():
            raise
    return _mo_strings(path, data)


def _mo_strings(path, data):
    """A PO store of an MO file's plain string tables, whatever its revision:
    each revision keeps them where 0.0 does, and adds the system-dependent
    ones after (left out)."""
    if data[:4] == b"\xde\x12\x04\x95":
        order = "<"
    elif data[:4] == b"\x95\x04\x12\xde":
        order = ">"
    else:
        raise ValueError("not an MO file")
    revision, count, originals, translations = struct.unpack(order + "4I", data[4:20])
    # Revisions 0.x and 1.x keep the plain tables here; another major
    # revision may not (#4175).
    if revision >> 16 not in (0, 1):
        raise ValueError("MO revision %d.%d" % (revision >> 16, revision & 0xffff))

    def spans(table):
        if table + 8 * count > len(data):
            raise ValueError("MO string table out of the file")
        found = []
        for n in range(count):
            length, offset = struct.unpack(order + "2I", data[table + 8 * n:table + 8 * n + 8])
            if offset + length > len(data):
                # Corrupt: refused rather than read cut short.
                raise ValueError("MO string out of the file")
            found.append((offset, length))
        return found
    spans = list(zip(spans(originals), spans(translations)))
    # Each string is stored once: strings adding up to more than the file
    # overlap, and would be copied once for each entry pointing at them.
    if sum(o[1] + t[1] for o, t in spans) > len(data):
        raise ValueError("MO strings overlap")
    pairs = [(data[o[0]:o[0] + o[1]], data[t[0]:t[0] + t[1]]) for o, t in spans]
    charset = "utf-8"
    for original, translation in pairs:
        if original == b"":
            match = _PO_CHARSET.search(translation)
            if match:
                try:
                    charset = codecs.lookup(match.group(1).decode("ascii")).name
                except LookupError:
                    pass
    store = po.pofile()
    store.filename = path
    for original, translation in pairs:
        if original == b"":
            # The header, as a PO file's: its Plural-Forms tells the forms.
            # A new pofile has a default one: it becomes the MO file's.
            header = store.header()
            if header is None:
                header = po.pounit("")
                store.addunit(header)
            header.target = translation.decode(charset, "replace")
            break
    for original, translation in pairs:
        if original == b"":
            continue
        context = None
        if b"\x04" in original:
            context, original = original.split(b"\x04", 1)
        sources = original.decode(charset, "replace").split("\0")
        forms = translation.decode(charset, "replace").split("\0")
        unit = po.pounit(multistring(sources) if len(sources) > 1 else sources[0])
        unit.target = multistring(forms) if len(sources) > 1 else forms[0]
        if context is not None:
            unit.setcontext(context.decode(charset, "replace"))
        store.addunit(unit)
    return store


def _strings_text(data):
    """A .strings file's text: UTF-16 with a byte order mark, or without one
    (NUL bytes say which order), else UTF-8."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16")
    if b"\0" in data[:2]:
        return data.decode("utf-16-be" if data[:1] == b"\0" else "utf-16-le")
    return data.decode("utf-8-sig")


def _read_strings(path, data):
    # Translate Toolkit's reader guesses the encoding, and takes UTF-8 for
    # UTF-16 when it guesses wrong.
    module, name, kwargs = MONOLINGUAL["strings"]
    store = getattr(_reader(module), name)(**kwargs)
    store.filename = path
    store.parse(_strings_text(data).encode("utf-8"))
    return store


def _is_header(entry):
    entry = _KEYWORD_LINE.sub(rb"\1 ", b"".join(entry)).splitlines()
    lines = [line.strip() for line in entry if not line.startswith(b"#")]
    return bool(lines[:1]) and _EMPTY_MSGID.fullmatch(lines[0]) is not None \
        and lines[1:2] != [] and lines[1].startswith(b"msgstr")


def po_pieces(path, size=None):
    """path in PO files of about size bytes, each starting with path's header.

    Entries are split where _po_entries() splits them.
    """
    size = size or PIECE_SIZE
    header, piece, length = b"", [], 0
    with open(path, "rb") as f:
        for entry in _po_entries(f):
            # A domain line before the header would hide it.
            entry = [line for line in entry if not _PO_DOMAIN.match(line)]
            if not entry:
                continue
            if not header and not piece and _is_header(entry):
                header = b"".join(entry) + _newline(entry)
                continue
            piece.append(b"".join(entry) + _newline(entry))
            length += len(piece[-1])
            if length >= size:
                yield header + b"".join(piece)
                piece, length = [], 0
    if piece:
        yield header + b"".join(piece)


def _read_tmx(path, data):
    store = tmx.tmxfile()
    store.filename = path
    store.parse(data)
    return store


def tmx_pieces(path, size=None):
    """path in TMX files of about size bytes, each with path's <header>.

    The <tu> elements are streamed, so the whole file is never held.
    """
    size = size or TMX_PIECE_SIZE
    header, piece, length = b"", [], 0

    def wrap():
        return (b'<?xml version="1.0" encoding="UTF-8"?>\n<tmx version="1.4">' + header
                + b"<body>" + b"".join(piece) + b"</body></tmx>")
    for _, elem in etree.iterparse(path, tag=("{*}header", "{*}tu"), huge_tree=True):
        if etree.QName(elem).localname == "header":
            header = etree.tostring(elem, with_tail=False)
        else:
            piece.append(etree.tostring(elem, with_tail=False))
            length += len(piece[-1])
        elem.clear(keep_tail=False)
        while elem.getprevious() is not None:
            del elem.getparent()[0]
        if length >= size:
            yield wrap()
            piece, length = [], 0
    if piece:
        yield wrap()


def _xliff_version(data):
    """The major version of the XLIFF document data: its root's version, or
    its namespace's; 1 if neither says, or data isn't XLIFF."""
    try:
        for _, root in etree.iterparse(io.BytesIO(data), events=("start",), huge_tree=True):
            return _root_version(root) if etree.QName(root).localname == "xliff" else 1
    except etree.XMLSyntaxError:
        pass
    return 1


def _root_version(root):
    version = root.get("version") or ""
    namespace = etree.QName(root).namespace or ""
    return 2 if version.startswith("2.") or not version and ":2." in namespace else 1


def _is_xliff(store):
    return isinstance(store, (xliff.xlifffile, xliff2.Xliff2File))


def _is_xliff2(store):
    return isinstance(store, xliff2.Xliff2File)


def _read_xliff(path, data, xliff_states=None):
    # As a whole file is read: one from po2xliff (datatype "po") with its
    # plural forms as one unit. XLIFF 2.0 with Translate Toolkit's reader of
    # it (#3979).
    reader = xliff2.Xliff2File if _xliff_version(data) == 2 else xliff.xlifffile
    store = reader.parsestring(data)
    store.filename = path
    return _accepted_xliff(store, xliff_states) if xliff_states else store


def xliff_pieces(path, size=None):
    """path in XLIFF files of about size bytes, each with one <file>'s attributes.

    The <trans-unit> elements, and gettext plural groups, are streamed, so
    the whole file is never held; in XLIFF 2.0, the <unit> elements.
    """
    size = size or XLIFF_PIECE_SIZE
    skeleton, piece, length = None, [], 0

    def wrap():
        before, after = skeleton
        return before + b"".join(piece) + after
    for event, elem in etree.iterparse(path, events=("start", "end"),
                                       tag=("{*}xliff", "{*}file", "{*}group", "{*}trans-unit",
                                            "{*}unit"),
                                       huge_tree=True):
        name = etree.QName(elem).localname
        if event == "start":
            if name == "xliff":
                root = elem
                version = _root_version(root)
            elif name == "file":
                # A piece holds the units of one <file>, under its attributes.
                if piece:
                    yield wrap()
                    piece, length = [], 0
                out = etree.Element(root.tag, root.attrib, nsmap=root.nsmap)
                body = etree.SubElement(out, elem.tag, elem.attrib)
                if version == 1:
                    body = etree.SubElement(body, etree.QName(etree.QName(elem).namespace,
                                                              "body"))
                body.append(etree.Comment("units"))
                skeleton = etree.tostring(out, xml_declaration=True,
                                          encoding="UTF-8").split(b"<!--units-->")
                # Raises for what the reader doesn't read, before any piece.
                _read_xliff(path, b"".join(skeleton))
            continue
        if version == 2:
            # XLIFF 2.0's units, out of any <group>; a group or file is
            # cleared once its units are taken.
            if name != "unit":
                if name in ("group", "file"):
                    elem.clear(keep_tail=False)
                    while elem.getprevious() is not None:
                        del elem.getparent()[0]
                continue
        # A gettext plural's forms are one message: their group goes whole.
        elif name == "trans-unit":
            if elem.getparent().get("restype") == "x-gettext-plurals":
                continue
        elif name != "group" or elem.get("restype") != "x-gettext-plurals":
            continue
        piece.append(etree.tostring(elem, with_tail=False))
        length += len(piece[-1])
        elem.clear(keep_tail=False)
        while elem.getprevious() is not None:
            del elem.getparent()[0]
        if length >= size:
            yield wrap()
            piece, length = [], 0
    if piece:
        yield wrap()


# Readers for files too large to hold whole, by extension, or by format
# whatever the extension: (format, piece size setting, pieces, read one
# piece).
_PIECES = {
    ".po": ("po", "PIECE_SIZE", po_pieces, _read_po),
    ".tmx": ("tmx", "TMX_PIECE_SIZE", tmx_pieces, _read_tmx),
    ".xlf": ("xliff", "XLIFF_PIECE_SIZE", xliff_pieces, _read_xliff),
    ".xliff": ("xliff", "XLIFF_PIECE_SIZE", xliff_pieces, _read_xliff),
}


def open_pieces(path, format=None, columns=None, header_row=False, xliff_states=None,
                size=None):
    """open_store() for path in pieces, or None if path is read whole.

    Every piece is parsed once first, so a file that can't be read is
    reported before any of it is imported.
    """
    if format is None:
        reader = _PIECES.get(os.path.splitext(path)[1])
    else:
        reader = next((reader for reader in _PIECES.values() if reader[0] == format), None)
    if reader is None:
        return None
    format, setting, pieces, read = reader
    if format == "xliff":
        read = functools.partial(read, xliff_states=xliff_states)
    size = size or globals()[setting]
    if os.path.getsize(path) <= size:
        return None
    if read is _read_po:
        # Written as UTF-8 under a Latin-1 header or not: decided once, for
        # every piece (#4186).
        with open(path, "rb") as f:
            read = functools.partial(read, utf8=utf8_written(iter(lambda: f.read(1 << 20), b"")))
    for piece in pieces(path, size):
        read(path, piece)
    return (read(path, piece) for piece in pieces(path, size))


def _singular_form(plural):
    """The form a Plural-Forms plural expression gives for n=1, or 0."""
    try:
        return int(gettext.c2py(plural)(1)) if plural else 0
    except (ValueError, ArithmeticError, RecursionError):
        return 0


_NEXTCLOUD_PLURAL = re.compile(r"_(.*)_::_.*_", re.DOTALL)


def _nextcloud_singulars(store):
    """Nextcloud keys a plural "_<singular>_::_<plural>_"; keep the singular."""
    plain = TranslationStore()
    plain.filename = store.filename
    plural = poheader.plural_re.findall(str(store._metadata.get("pluralForm", "")))
    form = _singular_form(plural[0] if plural else None)
    for unit in store.units:
        match = _NEXTCLOUD_PLURAL.fullmatch(str(unit.source))
        target = getattr(unit.target, "strings", [unit.target])
        converted = TranslationUnit(match.group(1) if match else str(unit.source))
        converted.target = str(target[form if form < len(target) else 0]) if target else ""
        plain.addunit(converted)
    return plain


def _read_csv(path, columns, header_row):
    # Translate Toolkit's reader guesses the dialect, and guesses wrong for
    # some files; with the columns given, read plain comma-separated values.
    store = TranslationStore()
    store.filename = path
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(io.StringIO(f.read())))
    if isinstance(header_row, str):
        # Text before the header row (a notice) isn't translations.
        start = next((n for n, row in enumerate(rows) if row[:1] == [header_row]), len(rows))
        rows = rows[start:]
    for row in rows[1:] if header_row else rows:
        values = dict(zip(columns, row))
        if values.get("source"):
            unit = TranslationUnit(values["source"])
            unit.target = values.get("target", "")
            store.addunit(unit)
    return store
