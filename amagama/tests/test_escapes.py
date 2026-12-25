#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""Escaped text in every imported format, read as its format means it and kept
so through the database and the API (#3914).

Each format's file is written as projects write it, its escapes in the
format's own syntax, and read through the import's own reading and pairing;
the text that would be stored must be the text a translator wrote. Storing
is the same for every format, so the database and API are tested once.
"""

import pytest
from click.testing import CliRunner
from translate.__version__ import ver as translate_version

from amagama.application import amagama_server_factory
from amagama.cli import manage
from amagama.updater.formats import open_store
from amagama.updater.pairing import paired_store
from amagama.tmdb import _encodable
from amagama.updater.pipeline import template_store


def stored(tmp_path, format, translation, template=None, encoding="utf-8"):
    """{source: target} of the text the import would store from translation
    (the file's text), paired with template (the English file's) if given,
    encoded as add_store encodes it: a surrogate pair joined, a unit it can't
    encode (an unpaired surrogate, NUL) left out. add_store's choice of
    units (_usable_unit, transcripts) isn't made: it isn't about escapes."""
    path = tmp_path / "af.file"
    path.write_bytes(translation.encode(encoding))
    store = open_store(str(path), format)
    if template is not None:
        english = tmp_path / "en.file"
        english.write_bytes(template.encode(encoding))
        store = paired_store(store, template_store(str(english), format))
    found = {}
    for unit in store.units:
        if unit.target and not unit.isheader():
            source, target = _encodable(str(unit.source)), _encodable(str(unit.target))
            if source is not None and target is not None:
                found[source] = target
    return found


# What every reader must keep as it is: text outside the basic plane, a
# combining mark, bidi marks, a non-breaking space and quotes of each kind.
PLAIN = "\U0001F600 \u00e9 (e\u0301) \u200f\u200e x\u00a0y \u00ab \u00bb \u201e\u201c \u2018\u2019"


# The formats a test below reads, registered by reads() as each is defined.
TESTED = set()


def reads(*formats):
    """Mark a test as testing formats (the import's names for them)."""
    def mark(function):
        TESTED.update(formats)
        return function
    return mark


# The cases each format reads wrongly today, as (written, meant, read, issue):
# a test fails when another is read wrongly, and when one of these is fixed,
# to be taken out.
KNOWN = {}


def check(tmp_path, format, cases, write, template=None, encoding="utf-8"):
    """Each (written, meant) of cases as the target of message m<n>, written
    with write(n, written) into one file (and the English "Message <n>" with
    template(n) for a monolingual format), read as meant but for KNOWN's."""
    translation = write([(n, written) for n, (written, _) in enumerate(cases)])
    english = template([n for n in range(len(cases))]) if template else None
    found = stored(tmp_path, format, translation, english, encoding)
    # The cases read otherwise: (written, meant, read).
    assert [(written, meant, found.get("Message %d" % n))
            for n, (written, meant) in enumerate(cases)
            if found.get("Message %d" % n) != meant] == [
        (written, meant, read) for written, meant, read, _ in KNOWN.get(format, [])]


# The database and the API: control characters, NUL and bytes past ASCII as
# PO's C escapes decode them (poparser_compat), and PLAIN.
ROUND_TRIP = [
    (r"\033[1mVet\033[0m", "\x1b[1mVet\x1b[0m"),
    (r"Klok\a\b\f\v", "Klok\a\b\f\v"),
    (r"\x41\101", "AA"),
    (r"Tab\t \"aanhaal\" \\n", "Tab\t \"aanhaal\" \\n"),
    # NUL can't be stored, and \xe9 isn't a character in UTF-8: as written.
    (r"Nul \0 en \xe9", r"Nul \0 en \xe9"),
    ("Reël\\nnuut", "Reël\nnuut"),
    (PLAIN, PLAIN),
]


def test_database_and_api(amagama_config, tmp_path, pg_connection):
    po = tmp_path / "af.po"
    po.write_text('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n' + "".join(
        'msgid "Message %d"\nmsgstr "%s"\n\n' % (n, written)
        for n, (written, _) in enumerate(ROUND_TRIP)), encoding="utf-8")
    runner = CliRunner()
    runner.invoke(manage, ("initdb", "-s", "en"))
    result = runner.invoke(manage, ("build_tmdb", "-s", "en", "-t", "af", "-i", str(po)))
    assert result.exit_code == 0, result.output
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT s.text, t.text FROM en.targets t JOIN en.sources s ON s.sid = t.sid")
        in_database = dict(cursor.fetchall())
    app = amagama_server_factory()
    with app.test_client() as client:
        for n, (_, meant) in enumerate(ROUND_TRIP):
            source = "Message %d" % n
            assert in_database[source] == meant
            suggestions = client.get("/api/v1/en/af/unit/" + source).get_json()
            assert [s["target"] for s in suggestions if s["source"] == source] == [meant]


# JSON's escapes, as in every JSON format.
JSON = [
    (r"Line\nnext", "Line\nnext"),
    (r"Tab\there", "Tab\there"),
    (r"Say \"hi\"", 'Say "hi"'),
    (r"Back\\slash", "Back\\slash"),
    (r"souffl\u00e9", "soufflé"),
    (r"\ud83d\ude00 smile", "😀 smile"),
    (r"a\/b", "a/b"),
    (PLAIN, PLAIN),
]


def json_object(entries, value=lambda n, text: '"%s"' % text):
    return "{\n%s\n}\n" % ",\n".join('  "m%d": %s' % (n, value(n, text)) for n, text in entries)


@reads("json")
def test_json(tmp_path):
    check(tmp_path, "json", JSON, json_object,
          lambda ns: json_object([(n, "Message %d" % n) for n in ns]))


# JavaScript's string escapes, in a translation module (#3845).
JS = JSON + [
    (r"\x41\u{1F600}", "A😀"),
    (r"it\'s", "it's"),
    (r"line \
joined", "line joined"),
    (r"\q unknown", "q unknown"),
]


@reads("js-module")
def test_js_module(tmp_path):
    def write(entries):
        return "export default %s" % json_object(entries)
    check(tmp_path, "js-module", JS, write, lambda ns: write([(n, "Message %d" % n) for n in ns]))


@reads("arb")
def test_arb(tmp_path):
    check(tmp_path, "arb", JSON, json_object,
          lambda ns: json_object([(n, "Message %d" % n) for n in ns]))


@reads("webextension")
def test_webextension(tmp_path):
    def write(entries):
        return json_object(entries, lambda n, text: '{"message": "%s"}' % text)
    check(tmp_path, "webextension", JSON, write,
          lambda ns: write([(n, "Message %d" % n) for n in ns]))


@reads("nextcloud-json")
def test_nextcloud_json(tmp_path):
    def write(entries):
        return '{"translations": {%s}, "pluralForm": "nplurals=2; plural=(n != 1);"}' % ", ".join(
            '"Message %d": "%s"' % (n, text) for n, text in entries)
    check(tmp_path, "nextcloud-json", JSON, write)


# XML's entities and character references, in every XML format.
XML = [
    ("Save &amp; close", "Save & close"),
    ("&lt;b&gt;bold&lt;/b&gt;", "<b>bold</b>"),
    ("Say &quot;hi&quot; &apos;now&apos;", "Say \"hi\" 'now'"),
    ("souffl&#233; &#xE9;", "soufflé é"),
    ("&#x1F600; smile", "😀 smile"),
    (PLAIN, PLAIN),
]


@reads("xliff")
def test_xliff(tmp_path):
    def write(entries):
        units = "".join('<trans-unit id="m%d"><source>Message %d</source><target>%s</target>'
                        '</trans-unit>' % (n, n, text) for n, text in entries)
        return ('<?xml version="1.0" encoding="UTF-8"?>\n<xliff version="1.2" '
                'xmlns="urn:oasis:names:tc:xliff:document:1.2"><file original="f" '
                'source-language="en" target-language="af" datatype="plaintext"><body>%s'
                '</body></file></xliff>\n' % units)
    check(tmp_path, "xliff", XML, write)


@reads("xliff-monolingual")
def test_xliff_monolingual(tmp_path):
    def write(entries):
        units = "".join('<trans-unit id="m%d" resname="m%d"><source>m%d</source>'
                        '<target>%s</target></trans-unit>' % (n, n, n, text) for n, text in entries)
        return ('<?xml version="1.0" encoding="UTF-8"?>\n<xliff version="1.2" '
                'xmlns="urn:oasis:names:tc:xliff:document:1.2"><file original="f" '
                'source-language="en" datatype="plaintext"><body>%s</body></file></xliff>\n' % units)
    check(tmp_path, "xliff-monolingual", XML, write,
          lambda ns: write([(n, "Message %d" % n) for n in ns]))


@reads("tmx")
def test_tmx(tmp_path):
    def write(entries):
        units = "".join('<tu><tuv xml:lang="en"><seg>Message %d</seg></tuv><tuv xml:lang="af">'
                        '<seg>%s</seg></tuv></tu>' % (n, text) for n, text in entries)
        return ('<?xml version="1.0" encoding="UTF-8"?>\n<tmx version="1.4"><header '
                'srclang="en" datatype="plaintext" segtype="sentence" adminlang="en" '
                'creationtool="t" creationtoolversion="1" o-tmf="t"/><body>%s</body></tmx>\n' % units)
    check(tmp_path, "tmx", XML, write)


@reads("ts")
def test_ts(tmp_path):
    def write(entries):
        messages = "".join('<message><source>Message %d</source><translation>%s</translation>'
                           '</message>' % (n, text) for n, text in entries)
        return ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE TS>\n<TS version="2.1" '
                'language="af"><context><name>C</name>%s</context></TS>\n' % messages)
    check(tmp_path, "ts", XML, write)


@reads("resx")
def test_resx(tmp_path):
    def write(entries):
        data = "".join('<data name="m%d" xml:space="preserve"><value>%s</value></data>' % (n, text)
                       for n, text in entries)
        return '<?xml version="1.0" encoding="utf-8"?>\n<root>%s</root>\n' % data
    check(tmp_path, "resx", XML, write, lambda ns: write([(n, "Message %d" % n) for n in ns]))


# Android's string resources: XML, then Android's own escapes and quoting:
# a bare double quote quotes, and is dropped.
ANDROID = [case for case in XML if "&quot;" not in case[0]] + [
    ("Say &quot;hi&quot; &apos;now&apos;", "Say hi 'now'"),
    (r"Don\'t", "Don't"),
    (r"Say \"hi\"", 'Say "hi"'),
    (r"Line\nnext", "Line\nnext"),
    (r"Tab\tx", "Tab\tx"),
    (r"Back\\slash", "Back\\slash"),
    (r"\@string", "@string"),
    (r"\?attr", "?attr"),
    (r"souffl\u00e9", "soufflé"),
    ("<![CDATA[<b>bold</b> & more]]>", "<b>bold</b> & more"),
    ("Spaces   collapse", "Spaces collapse"),
    ("Tabs\t\t and\n lines", "Tabs and lines"),
    ("100\u202f%, a\u2009b, c\u00a0d", "100\u202f%, a\u2009b, c\u00a0d"),
    ("&#160;Kept&#160;", "\u00a0Kept\u00a0"),
    (r"\u00a0Escaped\u00A0", "\u00a0Escaped\u00a0"),
    # A Supplementary Private Use character (an icon font's) is kept.
    ("\U000F00A0 icon", "\U000F00A0 icon"),
    ("Say <b>bold</b> and <i>it</i> now", "Say <b>bold</b> and <i>it</i> now"),
    ('"Quoted   keeps"', "Quoted   keeps"),
]


def android_resources(entries):
    return ('<?xml version="1.0" encoding="utf-8"?>\n<resources>\n%s</resources>\n' % "".join(
        '    <string name="m%d">%s</string>\n' % (n, text) for n, text in entries))


@reads("android")
def test_android(tmp_path):
    check(tmp_path, "android", ANDROID, android_resources,
          lambda ns: android_resources([(n, "Message %d" % n) for n in ns]))


# Compose Multiplatform's resources: XML, then only \n, \t, \uXXXX and \\
# (its build's handleSpecialCharacters); quotes and whitespace as written.
COMPOSE = XML + [
    (r"Line\nnext", "Line\nnext"),
    (r"Tab\tx", "Tab\tx"),
    (r"Back\\slash", "Back\\slash"),
    (r"souffl\u00e9", "soufflé"),
    (r"Don\'t", "Don\\'t"),
    (r"\@string", "\\@string"),
    # An escaped backslash masks what follows.
    (r"Masked \\u00e9 and \\n", r"Masked \u00e9 and \n"),
    ("Spaces   kept", "Spaces   kept"),
    ('"Quoted"', '"Quoted"'),
    ("  Ends kept ", "  Ends kept "),
    ("Say <b>bold</b>   and  more", "Say <b>bold</b>   and  more"),
]


@reads("compose")
def test_compose(tmp_path):
    check(tmp_path, "compose", COMPOSE, android_resources,
          lambda ns: android_resources([(n, "Message %d" % n) for n in ns]))


# Java properties: \u escapes, and :, =, # and spaces escaped.
PROPERTIES = [
    (r"souffl\u00e9", "soufflé"),
    (r"Tab\tx", "Tab\tx"),
    (r"Line\nnext", "Line\nnext"),
    (r"Back\\slash", "Back\\slash"),
    (r"Colon\: equals\= hash\#", "Colon: equals= hash#"),
    ("First \\\n    second", "First second"),
    (r"\ leading space", " leading space"),
    (r"\ud83d\ude00 smile", "😀 smile"),
]


def properties(entries):
    return "".join("m%d=%s\n" % (n, text) for n, text in entries)


def english_properties(ns):
    return properties([(n, "Message %d" % n) for n in ns])


@reads("properties", "properties-utf8", "properties-utf16")
@pytest.mark.parametrize("format, encoding", [
    ("properties", "iso-8859-1"), ("properties-utf8", "utf-8"), ("properties-utf16", "utf-16"),
])
def test_properties(tmp_path, format, encoding):
    cases = PROPERTIES + ([] if encoding == "iso-8859-1" else [(PLAIN, PLAIN)])
    check(tmp_path, format, cases, properties, english_properties, encoding)


@reads("xwiki-properties")
def test_xwiki_properties(tmp_path):
    # XWiki's messages with parameters double their apostrophes.
    cases = PROPERTIES[:5] + [("It''s {0}", "It's {0}"), ("It's done", "It's done")]
    check(tmp_path, "xwiki-properties", cases, properties, english_properties, "iso-8859-1")


@reads("joomla-ini")
def test_joomla_ini(tmp_path):
    cases = [
        # Older files' quotes, as Joomla documented them: "_QQ_".
        ('"Say "_QQ_"hi"_QQ_""', 'Say "hi"'),
        (r'"Say \"hi\""', 'Say "hi"'),
        ('"Tab and souffl\u00e9"', "Tab and soufflé"),
        ('"%s items"', "%s items"),
        ('"' + PLAIN + '"', PLAIN),
    ]

    def write(entries):
        return "".join("M%d=%s\n" % (n, text) for n, text in entries)
    check(tmp_path, "joomla-ini", cases, write,
          lambda ns: write([(n, '"Message %d"' % n) for n in ns]))


# PHP: single-quoted strings know \' and \\ only, double-quoted ones C's.
PHP = [
    (r"'It\'s'", "It's"),
    (r"'Back\\slash'", "Back\\slash"),
    (r"'Not\n an escape'", "Not\\n an escape"),
    (r'"Line\nnext"', "Line\nnext"),
    (r'"Tab\there"', "Tab\there"),
    (r'"\x41\101"', "AA"),
    (r'"souffl\u{e9}"', "soufflé"),
    # From Translate Toolkit 3.21.1, a PHP string's text marks an interpolated
    # variable as {$name} and so escapes a literal $, as Virtaal shows it.
    (r'"\$price"', "\\$price" if translate_version >= (3, 21, 1) else "$price"),
    (r'"Say \"hi\""', 'Say "hi"'),
    (r'"\xc3\xa9 utf-8"', "é utf-8"),
    (r'"It\'s kept"', "It\\'s kept"),
    (r'"\e[1mVet"', "\x1b[1mVet"),
    ("'" + PLAIN + "'", PLAIN),
]


@reads("php")
def test_php(tmp_path):
    def write(entries):
        return "<?php\n" + "".join("$lang['m%d'] = %s;\n" % (n, text) for n, text in entries)
    check(tmp_path, "php", PHP, write, lambda ns: write([(n, "'Message %d'" % n) for n in ns]))


@reads("laravel")
def test_laravel(tmp_path):
    def write(entries):
        return "<?php\n\nreturn [\n%s];\n" % "".join("    'm%d' => %s,\n" % (n, text)
                                                    for n, text in entries)
    check(tmp_path, "laravel", PHP, write, lambda ns: write([(n, "'Message %d'" % n) for n in ns]))


# YAML: double quotes take C's escapes and \u, \U; single quotes double theirs.
YAML = [
    (r'"Line\nnext"', "Line\nnext"),
    (r'"Tab\there"', "Tab\there"),
    (r'"\x41"', "A"),
    (r'"souffl\u00e9"', "soufflé"),
    (r'"\U0001F600 smile"', "😀 smile"),
    (r'"Say \"hi\""', 'Say "hi"'),
    (r'"Back\\slash"', "Back\\slash"),
    ("'It''s'", "It's"),
    (r"'Not\n an escape'", "Not\\n an escape"),
    ("'" + PLAIN + "'", PLAIN),
]


@reads("yaml")
def test_yaml(tmp_path):
    def write(entries):
        return "".join("m%d: %s\n" % (n, text) for n, text in entries)
    check(tmp_path, "yaml", YAML, write, lambda ns: write([(n, "Message %d" % n) for n in ns]))


@reads("ruby-yaml")
def test_ruby_yaml(tmp_path):
    def write(lang):
        return lambda entries: "%s:\n" % lang + "".join("  m%d: %s\n" % (n, text)
                                                       for n, text in entries)
    check(tmp_path, "ruby-yaml", YAML, write("af"),
          lambda ns: write("en")([(n, "Message %d" % n) for n in ns]))


@reads("strings")
def test_strings(tmp_path):
    # Apple's: C's escapes, and \U with four hex digits.
    cases = [
        (r"Say \"hi\"", 'Say "hi"'),
        (r"Line\nnext", "Line\nnext"),
        (r"Tab\tx", "Tab\tx"),
        (r"Back\\slash", "Back\\slash"),
        (r"souffl\U00E9", "soufflé"),
        (PLAIN, PLAIN),
    ]

    def write(entries):
        return "".join('"m%d" = "%s";\n' % (n, text) for n, text in entries)
    check(tmp_path, "strings", cases, write, lambda ns: write([(n, "Message %d" % n) for n in ns]))


@reads("dtd")
def test_dtd(tmp_path):
    # Mozilla's DTDs: entities and character references in quoted values.
    cases = [
        ("Save &amp; close", "Save & close"),
        ("Say &quot;hi&quot;", 'Say "hi"'),
        ("souffl&#233; &#xE9;", "soufflé é"),
        ("No-break&#160;space", "No-break\u00a0space"),
        # An escaped & before what reads as an entity stays escaped, to tell
        # it from a reference: Translate Toolkit's text, as Virtaal shows it.
        ("&amp;#233; escaped", "&amp;#233; escaped"),
        ("Brand &brandShortName; kept", "Brand &brandShortName; kept"),
        ("It's", "It's"),
        (PLAIN, PLAIN),
    ]

    def write(entries):
        return "".join('<!ENTITY m%d "%s">\n' % (n, text) for n, text in entries)
    check(tmp_path, "dtd", cases, write, lambda ns: write([(n, "Message %d" % n) for n in ns]))


@reads("fluent")
def test_fluent(tmp_path):
    # Fluent's text has no escapes: string literals in placeables do, and a
    # pattern is stored as translators write it, placeables and all.
    # Spaced as Fluent's own serialiser spaces them, as Virtaal shows them.
    cases = [
        ('Braces {"{"} and {"}"}', 'Braces { "{" } and { "}" }'),
        (r'Escaped {"\u00e9"}', r'Escaped { "\u00e9" }'),
        ("Count { $count }", "Count { $count }"),
        (PLAIN, PLAIN),
    ]

    def write(entries):
        return "".join("m%d = %s\n" % (n, text) for n, text in entries)
    check(tmp_path, "fluent", cases, write, lambda ns: write([(n, "Message %d" % n) for n in ns]))


@reads("csv")
def test_csv(tmp_path):
    cases = [
        ('"Say ""hi"", now"', 'Say "hi", now'),
        ('"Line\nnext"', "Line\nnext"),
        ("Plain text", "Plain text"),
        ('"' + PLAIN + '"', PLAIN),
    ]

    def write(entries):
        return "source,target\n" + "".join('"Message %d",%s\n' % (n, text)
                                            for n, text in entries)
    check(tmp_path, "csv", cases, write)


@reads("po", "po-mono")
@pytest.mark.parametrize("format", ["po", "po-mono"])
def test_po(tmp_path, format):
    cases = ROUND_TRIP

    def write(ids):
        return lambda entries: ('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
                                + "".join('\nmsgid "%s"\nmsgstr "%s"\n' % (ids(n), text)
                                          for n, text in entries))
    if format == "po":
        check(tmp_path, format, cases, write(lambda n: "Message %d" % n))
    else:
        check(tmp_path, format, cases, write(lambda n: "app.m%d" % n),
              lambda ns: write(lambda n: "app.m%d" % n)([(n, "Message %d" % n) for n in ns]))


@reads("tbx")
def test_tbx(tmp_path):
    def write(entries):
        terms = "".join('<termEntry><langSet xml:lang="en"><tig><term>Message %d</term></tig>'
                        '</langSet><langSet xml:lang="af"><tig><term>%s</term></tig></langSet>'
                        '</termEntry>' % (n, text) for n, text in entries)
        return ('<?xml version="1.0" encoding="UTF-8"?>\n<martif type="TBX" xml:lang="en">'
                '<text><body>%s</body></text></martif>\n' % terms)
    check(tmp_path, "tbx", XML, write)


@reads("xwiki-page")
def test_xwiki_page(tmp_path):
    # XWiki's page: XML around XWiki's properties, so both layers' escapes.
    cases = [
        ("Save &amp; close", "Save & close"),
        (r"soufflé", "soufflé"),
        ("It''s {0}", "It's {0}"),
        (r"Colon\: equals\=", "Colon: equals="),
        (PLAIN, PLAIN),
    ]

    def write(lang):
        return lambda entries: (
            '<?xml version="1.1" encoding="UTF-8"?>\n<xwikidoc><translation>1</translation>'
            '<language>%s</language><title/><content>%s</content></xwikidoc>\n'
            % (lang, "".join("m%d=%s\n" % (n, text) for n, text in entries)))
    check(tmp_path, "xwiki-page", cases, write("af"),
          lambda ns: write("")([(n, "Message %d" % n) for n in ns]))


@reads("mo")
def test_mo(tmp_path):
    # A compiled catalog holds its text as it is: nothing to unescape.
    from translate.storage import mo
    cases = ["\x1b[1mVet\x1b[0m", "Line\nnext \"quoted\" \\ back", PLAIN]
    store = mo.mofile()
    for n, text in enumerate(cases):
        unit = store.addsourceunit("Message %d" % n)
        unit.target = text
    path = tmp_path / "af.mo"
    path.write_bytes(bytes(store))
    found = {str(unit.source): str(unit.target) for unit in open_store(str(path), "mo").units
             if unit.target}
    assert [found.get("Message %d" % n) for n in range(len(cases))] == cases


@reads("xtb")
def test_chromium(tmp_path):
    # Chromium's .xtb: XML, paired by grit's id with the .grd's English.
    from amagama.updater import chromium
    grd = tmp_path / "strings.grd"
    grd.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<grit><release><messages>%s'
                   '</messages></release></grit>\n' % "".join(
                       '<message name="IDS_M%d" desc="d">Message %d</message>' % (n, n)
                       for n in range(len(XML))), encoding="utf-8")
    xtb = tmp_path / "strings_af.xtb"
    xtb.write_text('<?xml version="1.0" ?>\n<translationbundle lang="af">%s</translationbundle>\n'
                   % "".join('<translation id="%s">%s</translation>'
                             % (chromium.message_id("Message %d" % n), written)
                             for n, (written, _) in enumerate(XML)), encoding="utf-8")
    found = {str(unit.source): str(unit.target)
             for unit in chromium.paired_store(str(xtb), str(grd)).units}
    assert [found.get("Message %d" % n) for n in range(len(XML))] == [meant for _, meant in XML]


def test_every_format_tested():
    """A format the import reads has its escapes tested here, by a test that
    registered it (reads())."""
    from amagama.updater.formats import CHROMIUM, FORMATS, MONOLINGUAL
    assert set(FORMATS) | set(MONOLINGUAL) | {CHROMIUM} == TESTED
