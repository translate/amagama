#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import subprocess

import struct

import pytest
from click.testing import CliRunner
from translate.storage.poparser import PoParseError

from amagama.application import amagama_server_factory
from amagama.cli import manage
from amagama.tests.test_updater import block
# The app reads PO files with this loaded.
import amagama.poparser_compat  # noqa: F401
from amagama.updater import formats
from amagama.updater.formats import (check_format, open_pieces, open_store, po_pieces, tmx_pieces,
                                     xliff_pieces)

SAMPLES = {
    "po": 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
          'msgid "Save file"\nmsgstr "Stoor lêer"\n',
    "ts": '<?xml version="1.0"?><!DOCTYPE TS><TS version="2.1" language="af"><context>'
          '<name>C</name><message><source>Save file</source>'
          '<translation>Stoor lêer</translation></message></context></TS>',
    "tmx": '<?xml version="1.0"?><tmx version="1.4"><header srclang="en" datatype="plaintext" '
           'segtype="sentence" adminlang="en" o-tmf="x" creationtool="x" '
           'creationtoolversion="1"/><body><tu><tuv xml:lang="en"><seg>Save file</seg></tuv>'
           '<tuv xml:lang="af"><seg>Stoor lêer</seg></tuv></tu></body></tmx>',
    "tbx": '<?xml version="1.0"?><martif type="TBX" xml:lang="en"><text><body><termEntry>'
           '<langSet xml:lang="en"><tig><term>Save file</term></tig></langSet>'
           '<langSet xml:lang="af"><tig><term>Stoor lêer</term></tig></langSet>'
           '</termEntry></body></text></martif>',
    "xliff": '<?xml version="1.0"?><xliff version="1.2" '
             'xmlns="urn:oasis:names:tc:xliff:document:1.2"><file original="x" '
             'source-language="en" target-language="af" datatype="plaintext"><body>'
             '<trans-unit id="1" approved="yes"><source>Save file</source>'
             '<target>Stoor lêer</target></trans-unit></body></file></xliff>',
    "csv": '"location","source","target"\n"","Save file","Stoor lêer"\n',
    "nextcloud-json": '{"translations": {"Save file": "Stoor lêer"}, '
                      '"pluralForm": "nplurals=2; plural=(n != 1);"}',
}


@pytest.mark.parametrize("format", sorted(SAMPLES))
def test_read_whatever_the_extension(tmp_path, format):
    path = tmp_path / "af.data"
    path.write_text(SAMPLES[format], encoding="utf-8")
    store = open_store(str(path), format)
    assert [(u.source, u.target) for u in store.units if u.source] == [("Save file", "Stoor lêer")]


def test_extension_without_format(tmp_path):
    path = tmp_path / "af.po"
    path.write_text(SAMPLES["po"], encoding="utf-8")
    assert [u.target for u in open_store(str(path)).units if u.source] == ["Stoor lêer"]


def test_ts_plural_without_forms(tmp_path):
    """A TS plural with an empty or no translation element reads as
    untranslated; one with forms keeps them (#4244)."""
    path = tmp_path / "af.ts"
    path.write_text(
        '<?xml version="1.0"?><!DOCTYPE TS><TS version="2.1" language="af"><context>'
        '<name>C</name><message numerus="yes"><source>%n file(s)</source>'
        '<translation></translation></message><message numerus="yes">'
        '<source>%n dir(s)</source><translation type="unfinished"/></message>'
        '<message numerus="yes"><source>%n link(s)</source></message>'
        '<message numerus="yes"><source>%n tab(s)</source><translation>'
        '<numerusform>%n oortjie</numerusform><numerusform>%n oortjies</numerusform>'
        '</translation></message></context></TS>', encoding="utf-8")
    units = open_store(str(path)).units
    assert [(u.target, u.istranslated(), u.isfuzzy()) for u in units[:3]] == [("", False, False)] * 3
    assert units[3].target.strings == ["%n oortjie", "%n oortjies"]
    assert units[3].istranslated()


def test_unknown_format():
    with pytest.raises(ValueError, match="format must be one of android, arb, compose, csv, dtd"):
        check_format("toml")


def test_update_with_format(amagama_config, tmp_path):
    """Nextcloud keeps l10n/<lang>.json beside a .js copy of each."""
    repo = tmp_path / "repo"
    (repo / "core/l10n").mkdir(parents=True)
    (repo / "core/l10n/af.json").write_text(SAMPLES["nextcloud-json"], encoding="utf-8")
    (repo / "core/l10n/af.js").write_text("OC.L10N.register('core', {});")

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org",
                        "-C", str(repo)] + list(args), check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "l10n")
    sources = tmp_path / "sources.toml"
    sources.write_text(block("nextcloud", "git", url=repo.as_uri(),
                             files=["core/l10n/{lang}.json"], format="nextcloud-json"))
    amagama_config(UPDATER_SOURCES=str(sources), UPDATER_CACHE_DIR=str(tmp_path / "cache"),
                   UPDATER_WORKERS=1)
    result = CliRunner().invoke(manage, ("update", "-s", "en"))
    assert result.exit_code == 0, result.output
    assert "Imported 1 files: 1 units (0 skipped)." in result.output
    app = amagama_server_factory()
    with app.test_client() as client:
        response = client.get("/api/v1/en/af/unit/Save file")
    assert [c["target"] for c in response.get_json()] == ["Stoor lêer"]


@pytest.mark.parametrize("text, columns, header_row", [
    ("Save file,Stoor lêer\n", ["source", "target"], False),
    ("English,Afrikaans\nSave file,Stoor lêer\n", ["source", "target"], True),
    ("id,English,Afrikaans\n7,Save file,Stoor lêer\n", ["", "source", "target"], True),
    # Source in column 3, target in column 5; the rest ignored.
    ("id,area,English,note,Afrikaans,extra\n7,ui,Save file,button,Stoor lêer,x\n",
     ["", "", "source", "", "target"], True),
    # Rows before the header row (a notice, with commas) are skipped.
    ("NOTICE\n1. No part may be reproduced, adapted, or distributed.\n"
     '"Source Term",,"Translation"\n"Save file",,"Stoor lêer"\n', ["source", "", "target"],
     "Source Term"),
])
def test_csv_columns(tmp_path, text, columns, header_row):
    path = tmp_path / "af.csv"
    path.write_text(text, encoding="utf-8")
    store = open_store(str(path), "csv", columns=columns, header_row=header_row)
    assert [(u.source, u.target) for u in store.units] == [("Save file", "Stoor lêer")]


def test_update_csv(amagama_config, tmp_path):
    repo = tmp_path / "repo"
    (repo / "glossary").mkdir(parents=True)
    (repo / "glossary/af.csv").write_text("English,Afrikaans\nSave file,Stoor lêer\n",
                                          encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org",
                        "-C", str(repo)] + list(args), check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "csv")
    sources = tmp_path / "sources.toml"
    sources.write_text(block("glossary", "git", url=repo.as_uri(), files=["glossary/{lang}.csv"],
                             format="csv", columns=["source", "target"], header_row=True))
    amagama_config(UPDATER_SOURCES=str(sources), UPDATER_CACHE_DIR=str(tmp_path / "cache"),
                   UPDATER_WORKERS=1)
    result = CliRunner().invoke(manage, ("update", "-s", "en"))
    assert result.exit_code == 0, result.output
    assert "Imported 1 files: 1 units (0 skipped)." in result.output
    app = amagama_server_factory()
    with app.test_client() as client:
        response = client.get("/api/v1/en/af/unit/Save file")
        assert [c["target"] for c in response.get_json()] == ["Stoor lêer"]
        assert client.get("/api/v1/en/af/unit/English").status_code == 404 or \
            client.get("/api/v1/en/af/unit/English").get_json() == []


XLIFF = ('<?xml version="1.0"?><xliff version="1.2" '
         'xmlns="urn:oasis:names:tc:xliff:document:1.2"><file original="x" '
         'source-language="en" target-language="af" datatype="plaintext"><body>'
         '<trans-unit id="1"><source>No state</source><target>Geen</target></trans-unit>'
         '<trans-unit id="2"><source>Translated</source>'
         '<target state="translated">Vertaal</target></trans-unit>'
         '<trans-unit id="3"><source>Review</source>'
         '<target state="needs-review-translation">Hersien</target></trans-unit>'
         '<trans-unit id="4" approved="yes"><source>Approved</source>'
         '<target state="new">Goedgekeur</target></trans-unit>'
         '<trans-unit id="5"><source>Custom</source><target state="x-done">Klaar</target></trans-unit>'
         '<trans-unit id="6"><source>Empty</source><target state="translated"></target></trans-unit>'
         '</body></file></xliff>')


@pytest.mark.parametrize("states, expected", [
    (["translated", "final", "signed-off"], ["Translated", "Approved"]),
    (["none", "translated"], ["No state", "Translated", "Approved"]),
    (["x-done"], ["Approved", "Custom"]),
])
def test_xliff_states(tmp_path, states, expected):
    path = tmp_path / "af.xlf"
    path.write_text(XLIFF, encoding="utf-8")
    for format in (None, "xliff"):
        store = open_store(str(path), format, xliff_states=states)
        assert [u.source for u in store.units] == expected
        assert all(u.istranslated() for u in store.units)


def test_nextcloud_plurals(tmp_path):
    path = tmp_path / "de.json"
    path.write_text('{"translations": {"Save file": "Datei speichern", '
                    '"_%n file_::_%n files_": ["%n Datei", "%n Dateien"]}, '
                    '"pluralForm": "nplurals=2; plural=(n != 1);"}', encoding="utf-8")
    store = open_store(str(path), "nextcloud-json")
    assert [(u.source, u.target) for u in store.units] == [
        ("Save file", "Datei speichern"), ("%n file", "%n Datei")]


ARABIC_PLURAL = ("n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : n%100>=3 && n%100<=10 ? 3 "
                 ": n%100>=11 ? 4 : 5")


def test_nextcloud_plurals_form_for_one(tmp_path):
    path = tmp_path / "ar.json"
    path.write_text('{"translations": {"_%%n file_::_%%n files_": [%s]}, '
                    '"pluralForm": "nplurals=6; plural=%s;"}'
                    % (", ".join('"<form %d>"' % i for i in range(6)), ARABIC_PLURAL),
                    encoding="utf-8")
    store = open_store(str(path), "nextcloud-json")
    assert [(u.source, u.target) for u in store.units] == [("%n file", "<form 1>")]


@pytest.mark.parametrize("plural, one, most", [
    (ARABIC_PLURAL, "<form 1>", "<form 4>"),
    ("(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2)",
     "<form 0>", "<form 2>"),
    # A broken Plural-Forms: the language's own rule (Arabic's).
    ("n==1 ? 1 : (", "<form 1>", "<form 4>"),
])
@pytest.mark.parametrize("size", [None, 40])
def test_po_plurals_forms(tmp_path, plural, one, most, size):
    """A plural is read with its forms in the file's order; it's stored as its
    singular with the form for one and its plural with the form for most
    counts (#3351)."""
    from amagama import plurals
    path = tmp_path / "ar.po"
    path.write_bytes(('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
                      '"Plural-Forms: nplurals=6; plural=%s;\\n"\n\n'
                      'msgid "Save file"\nmsgstr "<save>"\n\n'
                      'msgid "%%d file"\nmsgid_plural "%%d files"\n%s'
                      % (plural, "".join('msgstr[%d] "<form %d>"\n' % (i, i) for i in range(6))))
                     .encode())
    stores = list(open_pieces(str(path), size=size)) if size else [open_store(str(path))]
    found = [plurals.entries(u, plurals.rule(store, "ar")) for store in stores
             for u in store.units if not u.isheader()]
    assert found == [None, ([("%d file", one), ("%d files", most)],
                            ["<form %d>" % i for i in range(6)], 6)]


PO_HEADER = b'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=ISO-8859-1\\n"\n\n'
PO_ENTRIES = (
    b'msgid "Save file"\nmsgstr "Stoor l\xeaer"\n\n'
    # Starts like a header, but isn't one.
    b'msgid ""\n"Open file"\nmsgstr "Maak l\xeaer oop"\n\n'
    b'#, fuzzy\nmsgid "Close file"\nmsgstr "Sluit"\n\n'
    b'msgid "Quit"\nmsgstr "Verlaat"\n'
)


def sources(stores):
    return [str(u.source) for store in stores for u in store.units if not u.isheader()]


def test_po_pieces(tmp_path):
    path = tmp_path / "af.po"
    path.write_bytes(PO_HEADER + PO_ENTRIES)
    pieces = list(po_pieces(str(path), size=40))
    assert len(pieces) > 1
    assert all(piece.startswith(PO_HEADER) for piece in pieces)
    stores = list(open_pieces(str(path), size=40))
    assert sources(stores) == sources([open_store(str(path))])
    assert [str(u.target) for u in stores[0].units if not u.isheader()] == ["Stoor lêer", "Maak lêer oop"]


@pytest.mark.parametrize("name", ["af.po", "af.po.txt", "af"])
@pytest.mark.parametrize("size", [None, 40])
def test_po_format_whatever_the_extension(tmp_path, name, size):
    """Domain lines and undecodable entries are handled for any name."""
    path = tmp_path / name
    path.write_bytes(MIXED_PO.replace(b'msgid ""', b'domain "app"\nmsgid ""', 1))
    stores = list(open_pieces(str(path), "po", size=size)) if size \
        else [open_store(str(path), "po")]
    assert sources(stores) == ["Save file", "Quit"]
    assert sum(store.undecodable for store in stores) == 1


def test_small_po_read_whole(tmp_path):
    path = tmp_path / "af.po"
    path.write_bytes(PO_HEADER + PO_ENTRIES)
    assert open_pieces(str(path)) is None
    assert open_pieces(str(path), format="po-mono", size=40) is None


def test_po_piece_unreadable(tmp_path):
    path = tmp_path / "af.po"
    path.write_bytes(PO_HEADER + PO_ENTRIES + b'\nmsgid "Broken\n')
    with pytest.raises(Exception):
        open_pieces(str(path), size=40)


def test_update_po_in_pieces(amagama_config, tmp_path, monkeypatch):
    monkeypatch.setattr(formats, "PIECE_SIZE", 40)
    repo = tmp_path / "repo"
    (repo / "po").mkdir(parents=True)
    (repo / "po/af.po").write_bytes(PO_HEADER + PO_ENTRIES)

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org",
                        "-C", str(repo)] + list(args), check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "l10n")
    sources_toml = tmp_path / "sources.toml"
    sources_toml.write_text(block("af", "git", url=repo.as_uri(), files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources_toml), UPDATER_CACHE_DIR=str(tmp_path / "cache"),
                   UPDATER_WORKERS=1)
    result = CliRunner().invoke(manage, ("update", "-s", "en"))
    assert result.exit_code == 0, result.output
    assert "Imported 1 files: 3 units (1 skipped)." in result.output
    app = amagama_server_factory()
    with app.test_client() as client:
        response = client.get("/api/v1/en/af/unit/Open file")
    assert [c["target"] for c in response.get_json()] == ["Maak lêer oop"]



def test_po_over_a_megabyte_in_pieces(tmp_path):
    """A PO file over 1 MB is read in pieces, as TMX and XLIFF are."""
    path = tmp_path / "es.po"
    entries = "".join('msgid "File %d"\nmsgstr "Archivo %d"\n\n' % (i, i) for i in range(70000))
    path.write_text('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n' + entries,
                    encoding="utf-8")
    assert 1024 * 1024 < path.stat().st_size < 8 * 1024 * 1024
    pieces = open_pieces(str(path))
    assert pieces is not None
    pieces = list(pieces)
    assert len(pieces) > 1
    assert sum(not unit.isheader() for piece in pieces for unit in piece.units) == 70000

@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_po_pieces_header_string_on_next_line(tmp_path, newline):
    """A header whose msgid's string begins on the next line (#4237) is still
    every piece's header."""
    path = tmp_path / "af.po"
    header = PO_HEADER.replace(b'msgid ""', b'msgid\n""', 1).replace(b'msgstr ""', b'msgstr\n""', 1)
    assert header != PO_HEADER
    path.write_bytes((header + PO_ENTRIES).replace(b"\n", newline))
    pieces = list(po_pieces(str(path), size=40))
    assert len(pieces) > 1
    assert all(piece.startswith(header.replace(b"\n", newline)) for piece in pieces)
    stores = list(open_pieces(str(path), size=40))
    assert [str(u.target) for store in stores for u in store.units if not u.isheader()] \
        == ["Stoor lêer", "Maak lêer oop", "Sluit", "Verlaat"]


def test_po_pieces_domain_before_header(tmp_path):
    """Every piece keeps the header, and so its charset."""
    path = tmp_path / "af.po"
    path.write_bytes(b'domain "app"\n' + PO_HEADER + PO_ENTRIES)
    stores = list(open_pieces(str(path), size=40))
    assert len(stores) > 1
    assert [str(u.target) for store in stores for u in store.units if not u.isheader()] \
        == ["Stoor lêer", "Maak lêer oop", "Sluit", "Verlaat"]


@pytest.mark.parametrize("size", [None, 40])
def test_po_domain_lines_ignored(tmp_path, size):
    """msgcat keeps gettext's domain lines; the parser doesn't accept them."""
    path = tmp_path / "af.po"
    path.write_bytes(PO_HEADER + b'domain "gmtp"\n\n' + PO_ENTRIES)
    stores = open_pieces(str(path), size=size) if size else [open_store(str(path))]
    assert sources(stores) == ["Save file", "Open file", "Close file", "Quit"]


def test_arb_null_keys_skipped(tmp_path):
    """A key Crowdin left untranslated (null) is skipped, with its @key
    metadata, and the rest of the file read (#3980)."""
    path = tmp_path / "app_sv.arb"
    path.write_text('{"@@locale": "sv", "s_required": null, "@s_required": {"description": "x"},'
                    ' "s_save": "Spara", "@s_save": {"description": "Save button"}}', encoding="utf-8")
    store = open_store(str(path), "arb")
    assert [(u.getid(), u.target or u.source) for u in store.units if u.getid() != "@"] == [
        ("s_save", "Spara")]


def test_php_parser_built_once(tmp_path):
    # More files than Python's recursion limit: the reader wraps the
    # parser's productions on each use.
    for i in range(1100):
        path = tmp_path / "a.php"
        path.write_text("<?php\n$string['k%d'] = 'v%d';\n" % (i, i))
        assert [u.target or u.source for u in open_store(str(path), "php").units] == ["v%d" % i]
    assert formats._php_parser.cache_info().misses == 1


@pytest.mark.parametrize("text, units", [
    # Another entry's value (MODX's lexicons).
    ("<?php\n$_lang['a'] = $_lang['b'];\n$_lang['b'] = 'Bewaar';\n$_lang['c'] = 'Sluit %s';\n",
     [("$_lang['b']", "Bewaar"), ("$_lang['c']", "Sluit %s")]),
    # A computed value (Pixelfed's auth.php), in a nested array too.
    ("<?php\nreturn ['age' => ''.(int) config('x', 16).'', 'failed' => 'Verkeerd',\n"
     "    'more' => ['n' => trans('x'), 'm' => 'Meer']];\n",
     [("return[]->'failed'", "Verkeerd"), ("return[]->'more'[]->'m'", "Meer")]),
])
def test_php_unreadable_values_skipped(tmp_path, text, units):
    """A value that isn't quoted text is skipped, the rest of the file read,
    as Translate Toolkit did before 3.21 (#3978)."""
    path = tmp_path / "af.php"
    path.write_text(text, encoding="utf-8")
    store = open_store(str(path), "php")
    assert [(u.getid(), u.target or u.source) for u in store.units] == units


# A UTF-8 file with text merged in from Latin-1 files: a translator's name
# in the header's comments and in an entry's, and one entry's translation.
MIXED_PO = (b'# Jes\xfas, 2000.\nmsgid ""\nmsgstr ""\n'
            b'"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
            b'msgid "Save file"\nmsgstr "Stoor l\xc3\xaaer"\n\n'
            b'msgid "Open file"\nmsgstr "Maak l\xeaer oop"\n\n'
            b'#. Thanks to Fran\xe7ois\nmsgid "Quit"\nmsgstr "Verlaat"\n')


@pytest.mark.parametrize("size", [None, 40])
def test_po_undecodable_entries_left_out(tmp_path, size):
    path = tmp_path / "af.po"
    path.write_bytes(MIXED_PO)
    stores = list(open_pieces(str(path), size=size)) if size else [open_store(str(path))]
    assert [(str(u.source), str(u.target)) for store in stores for u in store.units
            if not u.isheader()] == [("Save file", "Stoor lêer"), ("Quit", "Verlaat")]
    assert sum(store.undecodable for store in stores) == 1


@pytest.mark.parametrize("size", [None, 40])
def test_po_undecodable_crlf(tmp_path, size):
    path = tmp_path / "af.po"
    path.write_bytes(MIXED_PO.replace(b"\n", b"\r\n"))
    stores = list(open_pieces(str(path), size=size)) if size else [open_store(str(path))]
    assert sources(stores) == ["Save file", "Quit"]
    assert sum(store.undecodable for store in stores) == 1


@pytest.mark.parametrize("obsolete", [
    b'#~ msgid "Close"\n\n',
    b'#~ msgid "Close"\n',
    b'#, fuzzy\n#~ msgid "Close"\n#~\n#~ msgstr "Sluit"\n\n',
])
@pytest.mark.parametrize("size", [None, 40])
@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_po_obsolete_entry_left_out(tmp_path, size, obsolete, newline):
    path = tmp_path / "af.po"
    path.write_bytes((b'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                      + obsolete + b'msgid "Quit"\nmsgstr "Verlaat"\n').replace(b"\n", newline))
    stores = list(open_pieces(str(path), size=size)) if size else [open_store(str(path))]
    assert [(str(u.source), str(u.target)) for store in stores for u in store.units
            if not u.isheader()] == [("Quit", "Verlaat")]


@pytest.mark.parametrize("size", [None, 40])
def test_po_lf_entry_in_crlf_file(tmp_path, size):
    path = tmp_path / "af.po"
    path.write_bytes(b'msgid ""\r\nmsgstr ""\r\n"Content-Type: text/plain; charset=UTF-8\\n"\r\n\r\n'
                     b'msgid "Open"\r\nmsgstr "Maak oop"\r\n\r\n'
                     b'#. A menu item\nmsgid "Save file"\nmsgstr "Stoor l\xc3\xaaer"\n\r\n'
                     b'msgid "Quit"\r\nmsgstr "Verlaat"\r\n')
    stores = list(open_pieces(str(path), size=size)) if size else [open_store(str(path))]
    assert sources(stores) == ["Open", "Save file", "Quit"]


@pytest.mark.parametrize("size", [None, 40])
def test_po_undecodable_without_blank_lines(tmp_path, size):
    path = tmp_path / "af.po"
    path.write_bytes(b'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
                     b'msgid "Save file"\nmsgstr "Stoor l\xc3\xaaer"\n'
                     b'#, c-format\nmsgid "%d file"\nmsgid_plural "%d files"\n'
                     b'msgstr[0] "%d l\xc3\xaaer"\nmsgstr[1] "%d l\xc3\xaaers"\n'
                     b'msgctxt "menu"\nmsgid "Open file"\nmsgstr "Maak l\xeaer oop"\n'
                     b'msgid "Quit"\nmsgstr ""\n"Verlaat"\n'
                     b'#~ msgid "Close file"\n#~ msgstr "Maak l\xc3\xaaer toe"\n'
                     b'#~ msgid "Print"\n#~ msgstr "Druk"\n')
    stores = list(open_pieces(str(path), size=size)) if size else [open_store(str(path))]
    assert sources(stores) == ["Save file", "%d file", "Quit"]
    assert sum(store.undecodable for store in stores) == 1


def test_po_latin1_declared_nothing_left_out(tmp_path):
    path = tmp_path / "af.po"
    path.write_bytes(MIXED_PO.replace(b"charset=UTF-8", b"charset=ISO-8859-1"))
    # Every byte decodes in Latin-1.
    assert open_store(str(path)).undecodable == 0


@pytest.mark.parametrize("size", [None, 40])
def test_update_undecodable_entries_skipped(amagama_config, tmp_path, monkeypatch, size):
    if size:
        monkeypatch.setattr(formats, "PIECE_SIZE", size)
    repo = tmp_path / "repo"
    (repo / "po").mkdir(parents=True)
    (repo / "po/af.po").write_bytes(MIXED_PO)
    subprocess.run(["sh", "-c", "git init -q -b main && git add . && git -c user.name=t "
                    "-c user.email=t@example.org commit -q -m l10n"], cwd=repo, check=True)
    sources_toml = tmp_path / "sources.toml"
    sources_toml.write_text(block("af", "git", url=repo.as_uri(), files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources_toml), UPDATER_CACHE_DIR=str(tmp_path / "cache"),
                   UPDATER_WORKERS=1)
    result = CliRunner().invoke(manage, ("update", "-s", "en"))
    assert result.exit_code == 0, result.output
    assert "Imported 1 files: 2 units (1 skipped)." in result.output


def test_po_unknown_charset_read_as_utf8(tmp_path):
    """gettext's placeholder CHARSET, left in files never filled in."""
    path = tmp_path / "af.po"
    path.write_bytes(MIXED_PO.replace(b"charset=UTF-8", b"charset=CHARSET"))
    store = open_store(str(path))
    assert [str(u.source) for u in store.units if not u.isheader()] == ["Save file", "Quit"]
    assert store.undecodable == 1


TMX = (b'<?xml version="1.0" encoding="UTF-8"?>\n<tmx version="1.4">\n'
       b'<header srclang="en-US" datatype="plaintext" segtype="sentence" o-tmf="x" '
       b'adminlang="en" creationtool="t" creationtoolversion="1"></header>\n<body>\n%s</body>\n</tmx>\n')


def tmx_unit(tuid, source, target):
    return ('<tu tuid="%s" srclang="en-US"><tuv xml:lang="en-US"><seg>%s</seg></tuv>'
            '<tuv xml:lang="de"><seg>%s</seg></tuv></tu>\n' % (tuid, source, target)).encode()


def test_tmx_pieces(tmp_path):
    path = tmp_path / "de.tmx"
    units = [("a", "Save file", "Datei speichern"), ("b", "Open file", "Datei öffnen"),
             ("c", "Close", "Schließen"), ("d", "Quit", "Beenden"),
             # Left over for a last, smaller piece.
             ("e", "Help", "Hilfe")]
    path.write_bytes(TMX % b"".join(tmx_unit(*u) for u in units))
    assert len(list(tmx_pieces(str(path), size=200))) > 1
    stores = list(open_pieces(str(path), size=200))
    whole = open_store(str(path))
    assert [(u.getid(), str(u.source), str(u.target)) for s in stores for u in s.units] \
        == [(u.getid(), str(u.source), str(u.target)) for u in whole.units]
    assert open_pieces(str(path)) is None


def test_tmx_piece_unreadable(tmp_path):
    path = tmp_path / "de.tmx"
    path.write_bytes(TMX % (tmx_unit("a", "Save", "Speichern") * 10 + b"<tu><tuv>"))
    with pytest.raises(Exception):
        open_pieces(str(path), size=200)


@pytest.mark.parametrize("format, encoding", [("properties-utf8", "utf-8"),
                                              ("properties-utf16", "utf-16")])
def test_properties_encodings(tmp_path, format, encoding):
    path = tmp_path / "Bundle_ar.properties"
    path.write_bytes("open=فتح الملف\n".encode(encoding))
    assert [str(u.target or u.source) for u in open_store(str(path), format).units] == ["فتح الملف"]


XLIFF_DOC = (b'<?xml version="1.0" encoding="UTF-8"?>\n'
         b'<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">\n%s</xliff>\n')
XLIFF_FILE = (b'<file original="%s" source-language="en" target-language="%s" datatype="plaintext">'
              b'<header><note>Tool data</note></header><body>\n%s</body></file>\n')


def xliff_unit(uid, source, target, state="translated"):
    return ('<trans-unit id="%s"><source>%s</source><target state="%s">%s</target>'
            '</trans-unit>\n' % (uid, source, state, target)).encode()


def xliff_units(stores):
    return [(u.getid(), str(u.source), str(u.target), u.get_state_n())
            for store in stores for u in store.units]


def test_xliff_pieces(tmp_path):
    path = tmp_path / "de.xlf"
    path.write_bytes(XLIFF_DOC % (
        XLIFF_FILE % (b"a.txt", b"de", xliff_unit("1", "Save file", "Datei speichern")
                      + b"<group>" + xliff_unit("2", "Open file", "Datei öffnen")
                      + xliff_unit("3", "Close", "Schließen", "needs-review-translation")
                      + b"</group>" + xliff_unit("4", "Quit", "Beenden"))
        + XLIFF_FILE % (b"b.txt", b"de-CH", xliff_unit("1", "Help", "Hilfe"))))
    pieces = list(xliff_pieces(str(path), size=200))
    assert len(pieces) > 2
    stores = list(open_pieces(str(path), size=200))
    assert xliff_units(stores) == xliff_units([open_store(str(path))])
    # A piece holds one <file>'s units, under its attributes.
    assert [(s.units[0].getid().split("\x04")[0], s.gettargetlanguage()) for s in stores][-1] \
        == ("b.txt", "de-CH")
    assert {s.gettargetlanguage() for s in stores[:-1]} == {"de"}
    assert [s.gettargetlanguage() for s in map(formats._read_xliff, [path] * 2,
                                               xliff_pieces(str(path), size=10000))] == ["de", "de-CH"]
    assert open_pieces(str(path)) is None


def test_xliff_pieces_plurals(tmp_path):
    path = tmp_path / "ru.xlf"
    path.write_bytes(XLIFF_DOC % (XLIFF_FILE % (b"a.po", b"ru", xliff_unit("1", "Save", "S")
        + b'<group id="2" restype="x-gettext-plurals">' + xliff_unit("2[0]", "%d file", "F0")
        + xliff_unit("2[1]", "%d files", "F1") + xliff_unit("2[2]", "%d files", "F2")
        + b"</group>" + xliff_unit("3", "Quit", "Q"))).replace(b"plaintext", b"po"))
    stores = list(open_pieces(str(path), size=10))
    assert len(stores) == 3
    assert [(str(u.source), str(u.target), u.hasplural()) for s in stores for u in s.units] \
        == [(str(u.source), str(u.target), u.hasplural()) for u in open_store(str(path)).units] \
        == [("Save", "S", False), ("%d file", "F0", True), ("Quit", "Q", False)]


def test_xliff_pieces_without_namespace(tmp_path):
    path = tmp_path / "de.xliff"
    path.write_bytes(XLIFF_DOC.replace(b' xmlns="urn:oasis:names:tc:xliff:document:1.2"', b"")
                     .replace(b'version="1.2"', b'version="1.1"')
                     % (XLIFF_FILE % (b"a.txt", b"de", xliff_unit("1", "Save", "Speichern") * 5)))
    stores = list(open_pieces(str(path), size=100))
    assert len(stores) > 1
    assert xliff_units(stores) == xliff_units([open_store(str(path))])


def test_xliff_pieces_states(tmp_path):
    path = tmp_path / "de.xlf"
    path.write_bytes(XLIFF_DOC % (XLIFF_FILE % (b"a.txt", b"de", b"".join(
        xliff_unit(str(i), "Save %d" % i, "Speichern %d" % i, state)
        for i, state in enumerate(["translated", "needs-review-translation", "new"] * 3)))))
    states = ["needs-review-translation"]
    stores = list(open_pieces(str(path), xliff_states=states, size=200))
    assert len(stores) > 1
    assert [str(u.source) for s in stores for u in s.units] \
        == [str(u.source) for u in open_store(str(path), xliff_states=states).units] \
        == ["Save 1", "Save 4", "Save 7"]


def xliff2_doc(units, version=b' version="2.0"'):
    return (b'<?xml version="1.0"?><xliff' + version
            + b' xmlns="urn:oasis:names:tc:xliff:document:2.0" srcLang="en" trgLang="de">'
            b'<file id="f">' + units + b'</file></xliff>')


def xliff2_unit(uid, source, target, state=b"translated"):
    return (b'<unit id="%s"><segment state="%s"><source>%s</source><target>%s</target>'
            b'</segment></unit>' % (uid, state, source, target))


def xliff2_units(n=0):
    """Four units, the middle two in a group, their ids numbered from n."""
    ids = [b"%d" % (n + i) for i in range(1, 5)]
    return (xliff2_unit(ids[0], b"Save", b"Speichern")
            + b'<group id="g%d">' % n + xliff2_unit(ids[1], b"Open", b"\xc3\x96ffnen", b"final")
            + xliff2_unit(ids[2], b"Close", b"Schlie\xc3\x9fen", b"initial") + b'</group>'
            + xliff2_unit(ids[3], b"Quit", b"Beenden", b"reviewed"))


XLIFF2_UNITS = xliff2_units()


@pytest.mark.parametrize("name, format", [
    ("de.xlf", None), ("de.xlf", "xliff"), ("de.xml", None), ("de.xliff", "xliff-monolingual")])
def test_xliff_2(tmp_path, name, format):
    """XLIFF 2.0 is read with its own reader, its segments' states as its
    units' (#3979)."""
    path = tmp_path / name
    path.write_bytes(xliff2_doc(XLIFF2_UNITS))
    store = open_store(str(path), format)
    assert [(str(u.source), str(u.target), u.isfuzzy()) for u in store.units] == [
        ("Save", "Speichern", False), ("Open", "Öffnen", False), ("Close", "Schließen", True),
        ("Quit", "Beenden", False)]


def test_xliff_2_by_namespace(tmp_path):
    """An XLIFF 2.0 file without a version is told by its namespace."""
    path = tmp_path / "de.xlf"
    path.write_bytes(xliff2_doc(XLIFF2_UNITS, version=b""))
    assert len(open_store(str(path)).units) == 4


@pytest.mark.parametrize("states, expected", [
    (["translated"], ["Save", "Open", "Quit"]),
    (["initial"], ["Open", "Close", "Quit"]),
])
def test_xliff_2_states(tmp_path, states, expected):
    """XLIFF 2.0's segment states count for xliff_states; reviewed and final
    are approved, so always taken."""
    path = tmp_path / "de.xlf"
    path.write_bytes(xliff2_doc(XLIFF2_UNITS))
    store = open_store(str(path), "xliff", xliff_states=states)
    assert [str(u.source) for u in store.units] == expected


def test_xliff_2_pieces(tmp_path):
    """An XLIFF 2.0 file too big to read whole is read in pieces of its
    units, those in a group too, as read whole (#3979)."""
    path = tmp_path / "de.xlf"
    path.write_bytes(xliff2_doc(b"".join(xliff2_units(4 * i) for i in range(5))))
    stores = list(open_pieces(str(path), size=300))
    assert len(stores) > 2
    assert [(str(u.source), str(u.target)) for s in stores for u in s.units] \
        == [(str(u.source), str(u.target)) for u in open_store(str(path)).units]
    states = ["initial"]
    assert [str(u.source) for s in open_pieces(str(path), xliff_states=states, size=300)
            for u in s.units] \
        == [str(u.source) for u in open_store(str(path), xliff_states=states).units]


def test_xliff_piece_unreadable(tmp_path):
    path = tmp_path / "de.xlf"
    path.write_bytes(XLIFF_DOC % (XLIFF_FILE % (b"a.txt", b"de", xliff_unit("1", "Save", "Speichern")
                                            * 10 + b"<trans-unit><source>")))
    with pytest.raises(Exception):
        open_pieces(str(path), size=200)


def test_fluent_duplicate_id(tmp_path):
    """A Fluent file defining a message twice keeps the first definition, as
    Fluent does, instead of being left out (#3850)."""
    path = tmp_path / "de.ftl"
    path.write_text("save = Speichern\nopen = Öffnen\nsave = Sichern\n"
                    "-brand = Firefox\n-brand = Fuchs\nbrand = Marke\n", encoding="utf-8")
    store = open_store(str(path), "fluent")
    # A message and a term may share a name.
    assert [(unit.getid(), str(unit.source)) for unit in store.units] == [
        ("save", "Speichern"), ("open", "Öffnen"), ("-brand", "Firefox"), ("brand", "Marke")]


def test_fluent_without_duplicates(tmp_path, monkeypatch):
    """A file with no duplicate is parsed once, by Translate Toolkit alone."""
    import fluent.syntax

    def again(*args, **kwargs):
        raise AssertionError("parsed a second time")
    monkeypatch.setattr(fluent.syntax, "parse", again)
    path = tmp_path / "de.ftl"
    path.write_text("save = Speichern\n    .title = Sichern\n-brand = Firefox\n",
                    encoding="utf-8")
    assert [(unit.getid(), str(unit.source)) for unit in open_store(str(path), "fluent").units] == [
        ("save", "Speichern\n.title = Sichern"), ("-brand", "Firefox")]


def test_fluent_junk_still_refused(tmp_path):
    path = tmp_path / "de.ftl"
    path.write_text("save = Speichern\nsave = Sichern\n= broken\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Parsing error"):
        open_store(str(path), "fluent")


def keyed_po(*pairs):
    return ('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n' +
            "".join('\nmsgid "%s"\nmsgstr "%s"\n' % pair for pair in pairs)).encode("utf-8")


KEYS = ["worldedit.selection.cuboid.primary", "commands.wedit:blocks.changed",
        "settings_title", "Common:label:cancel", "app.name"]


@pytest.mark.parametrize("ids, expected", [
    (KEYS, True),
    # One English message in five is still keyed.
    (KEYS[:4] + ["Open the file"], True),
    (KEYS[:3] + ["Open the file", "Save"], False),
    # Ordinary PO: words, hyphenated words and file names among them.
    (["Open", "Save", "E-mail", "Wi-Fi", "Built-in", "README.md"], False),
    (["File", "Edit", "View", "Help", "Quit"], False),
    # Hyphenated English words, as KDE's are.
    (["Double-click", "Middle-click", "Left-click", "Right-click", "Click-and-drag"], False),
    # Too few to tell.
    (KEYS[:4], False),
])
def test_keyed(ids, expected):
    """A PO file whose msgids are keys rather than English (#3889)."""
    store = formats._read_po("x.po", keyed_po(*[(i, "x") for i in ids]))
    assert formats.keyed(store) is expected


def test_keyed_names_kept():
    """Names translated as themselves (image files in docs, device names)
    aren't keys, nor are untranslated messages counted."""
    names = ["shortcuts-add-empty.png", "shortcuts-added.png", "Boxes_new_machine.png",
             "qemu-x86-q35", "ne2k_pci", "virtio.9p"]
    assert not formats.keyed(formats._read_po("x.po", keyed_po(*[(n, n) for n in names])))
    # Untranslated: the five keys translated make it keyed, whatever else.
    pairs = [(key, "x") for key in KEYS] + [("Open the file %d" % n, "") for n in range(5)]
    assert formats.keyed(formats._read_po("x.po", keyed_po(*pairs)))
    # Fuzzy ones aren't imported, so they don't count either.
    fuzzy = keyed_po(*[(key, "x") for key in KEYS]).replace(b'\nmsgid "', b'\n#, fuzzy\nmsgid "')
    assert not formats.keyed(formats._read_po("x.po", fuzzy))


def test_keyed_template():
    """The English of PO keyed by id is in its msgstrs."""
    english = keyed_po(*[(key, "Text %d" % n) for n, key in enumerate(KEYS)])
    assert formats.keyed_template("en.po", english)
    # Most of its msgstrs (80%) hold the English.
    keys = KEYS + [key + "2" for key in KEYS]
    some = [(key, "Text" if n < 8 else "") for n, key in enumerate(keys)]
    assert formats.keyed_template("en.po", keyed_po(*some))
    some = [(key, "Text" if n < 7 else "") for n, key in enumerate(keys)]
    assert not formats.keyed_template("en.po", keyed_po(*some))
    # A keyed POT has no English to pair with.
    assert not formats.keyed_template("en.po", keyed_po(*[(key, "") for key in KEYS]))
    assert not formats.keyed_template("en.po", keyed_po(*[("Open %d" % n, "") for n in range(6)]))


def test_po_keyword_string_on_next_line():
    """A keyword's string may begin on the next line, as gettext reads it
    and Translate Toolkit doesn't (#4237); without a string it's still an
    error."""
    data = ('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
            '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n\n'
            'msgctxt\n"menu"\nmsgid\n"Open"\nmsgstr \n"Apri"\n\n'
            'msgid "Save"\nmsgstr\t\n  "Salva "\n"file"\n\n'
            'msgid "%d file"\nmsgid_plural\n"%d files"\nmsgstr[0]\n"%d file"\nmsgstr[1]\n"%d file"\n'
            ).encode("utf-8")
    store = formats._read_po("it.po", data)
    units = {unit.source: unit for unit in store.units if not unit.isheader()}
    assert (units["Open"].getcontext(), units["Open"].target) == ("menu", "Apri")
    assert units["Save"].target == "Salva file"
    assert list(units["%d file"].target.strings) == ["%d file", "%d file"]
    # A plain msgstr so written for one plural form is its msgstr[0] (#4176).
    one = data.replace(b'msgstr[0]\n"%d file"\nmsgstr[1]\n"%d file"\n', b'msgstr\n"%d file"\n')
    store = formats._read_po("ko.po", one)
    assert [list(u.target.strings) for u in store.units if u.hasplural()] == [["%d file"]]
    # A keyword with no string at all is still unreadable.
    with pytest.raises(PoParseError):
        formats._read_po("it.po", b'msgid "Save"\nmsgstr\n\nmsgid "Open"\nmsgstr "Apri"\n')


def test_po_plural_with_plain_msgstr():
    """A plural entry with a plain msgstr, as Crowdin writes a language of one
    plural form, is read as its msgstr[0]; Translate Toolkit failed on the
    whole file (#4176)."""
    data = ('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
            '"Plural-Forms: nplurals=1; plural=0;\\n"\n\n'
            '#, php-format\nmsgid "%s min"\nmsgid_plural "%s mins"\nmsgstr "%s분"\n\n'
            'msgid "Save"\nmsgstr "저장"\n\n'
            # A tab after the keyword, as PO allows.
            'msgid "%s day"\nmsgid_plural "%s days"\nmsgstr\t"%s일"\n\n'
            'msgid "%s hour"\nmsgid_plural "%s hours"\nmsgstr[0] "%s시간"\n').encode("utf-8")
    store = formats._read_po("ko.po", data)
    units = {unit.source: unit for unit in store.units if not unit.isheader()}
    assert units["%s min"].hasplural() and list(units["%s min"].target.strings) == ["%s분"]
    assert units["Save"].target == "저장"
    assert list(units["%s hour"].target.strings) == ["%s시간"]
    assert list(units["%s day"].target.strings) == ["%s일"]


@pytest.mark.parametrize("charset", ["ISO-8859-1", "iso-8859-15", "CP1252", "latin1", "L1"])
def test_po_utf8_declared_latin1(charset):
    """A PO file written as UTF-8 under a Latin-1 header is read as UTF-8;
    a genuine Latin-1 one as Latin-1 (#4186)."""
    def po(text_bytes):
        return (b'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=' + charset.encode()
                + b'\\n"\n\nmsgid "Files"\nmsgstr "' + text_bytes + b'"\n')
    utf8 = formats._read_po("nso.po", po("Difaele tša".encode("utf-8")))
    latin = formats._read_po("af.po", po("Lêers".encode("latin-1")))
    assert [str(u.target) for u in utf8.units if not u.isheader()] == ["Difaele tša"]
    assert [str(u.target) for u in latin.units if not u.isheader()] == ["Lêers"]


def test_po_utf8_declared_header_only():
    """Only a header's charset is read: a file without one keeps its text,
    a charset in it included (#4186)."""
    data = 'msgid "charset=ISO-8859-1"\nmsgstr "tša"\n'.encode("utf-8")
    assert formats._utf8_as_declared(data) == data


@pytest.mark.parametrize("utf8", [True, False])
def test_po_utf8_declared_in_pieces(tmp_path, utf8):
    """A file read in pieces is taken as UTF-8 or not as a whole: a genuine
    Latin-1 one whose piece happens to hold a valid UTF-8 pair stays
    Latin-1 (#4186)."""
    header = b'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=ISO-8859-1\\n"\n\n'
    if utf8:
        entries = ['msgid "File %d"\nmsgstr "Lêer %d"\n' % (n, n) for n in range(40)]
        data = header + "\n".join(entries).encode("utf-8")
        expected = ["Lêer %d" % n for n in range(40)]
    else:
        # A piece of Â and a no-break space (C2 A0, valid UTF-8), another of ê.
        entries = [b'msgid "A %d"\nmsgstr "\xc2\xa0%d"\n' % (n, n) for n in range(20)] + \
                  [b'msgid "B %d"\nmsgstr "L\xeaer %d"\n' % (n, n) for n in range(20)]
        data = header + b"\n".join(entries)
        expected = ["\u00c2\u00a0%d" % n for n in range(20)] + ["Lêer %d" % n for n in range(20)]
    path = tmp_path / "af.po"
    path.write_bytes(data)
    pieces = formats.open_pieces(str(path), size=200)
    assert pieces is not None
    targets = [str(unit.target) for store in pieces for unit in store.units if not unit.isheader()]
    assert targets == expected


def mo_bytes(entries, revision=0):
    """An MO file of entries ({original: translation} as bytes), laid out as
    msgfmt lays it out, with the given revision."""
    keys = sorted(entries)
    ids = strs = b""
    offsets = []
    for key in keys:
        offsets.append((len(ids), len(key), len(strs), len(entries[key])))
        ids += key + b"\0"
        strs += entries[key] + b"\0"
    start = 7 * 4 + 16 * len(keys)
    koffsets, voffsets = [], []
    for o1, l1, o2, l2 in offsets:
        koffsets += [l1, o1 + start]
        voffsets += [l2, o2 + start + len(ids)]
    return (struct.pack("<7I", 0x950412de, revision, len(keys), 7 * 4, 7 * 4 + 8 * len(keys), 0, 0)
            + struct.pack("<%dI" % len(koffsets), *koffsets)
            + struct.pack("<%dI" % len(voffsets), *voffsets) + ids + strs)


@pytest.mark.parametrize("revision", [0, 0x00010001])
def test_mo_revisions(tmp_path, revision):
    """An MO file of revision 1.1, which Translate Toolkit refuses, reads as
    one of revision 0 does (#4175)."""
    path = tmp_path / "GConf2.mo"
    # Latin-1, as the header says: the header's charset reads it.
    path.write_bytes(mo_bytes({
        b"": b"Content-Type: text/plain; charset=ISO-8859-1\n"
             b"Plural-Forms: nplurals=2; plural=(n != 1);\n",
        b"File": "Lêer".encode("latin-1"),
        b"menu\x04Open": b"Maak oop",
        b"%d file\0%d files": "%d lêer\0%d lêers".encode("latin-1")}, revision))
    store = formats.open_store(str(path))
    units = {(unit.getcontext() or None, str(unit.source)): unit for unit in store.units
             if not unit.isheader() and str(unit.source)}
    assert str(units[(None, "File")].target) == "Lêer"
    assert str(units[("menu", "Open")].target) == "Maak oop"
    assert list(units[(None, "%d file")].target.strings) == ["%d lêer", "%d lêers"]
    # Its header kept, with the plural rule.
    assert "nplurals=2" in str(store.units[0].target) and store.units[0].isheader()


def test_mo_corrupt(tmp_path):
    """A string reaching past the end of the file is refused, not read cut
    short (#4175)."""
    data = bytearray(mo_bytes({b"": b"", b"File": b"Leer"}, 0x00010001))
    # The second translation's length: much longer than the file.
    struct.pack_into("<I", data, 28 + 16 + 8, 10_000)
    path = tmp_path / "bad.mo"
    path.write_bytes(bytes(data))
    with pytest.raises(ValueError, match="out of the file"):
        formats.open_store(str(path))


def test_mo_overlapping_strings(tmp_path):
    """Entries pointing at one stretch of the file many times are refused,
    not copied once each (#4175)."""
    count, start = 2000, 7 * 4 + 16 * 2000
    text = b"x" * 1000
    tables = struct.pack("<%dI" % (2 * count), *[1000, start] * count)
    data = struct.pack("<7I", 0x950412de, 0x00010001, count, 7 * 4, 7 * 4 + 8 * count, 0, 0) \
        + tables + tables + text
    path = tmp_path / "overlap.mo"
    path.write_bytes(data)
    with pytest.raises(ValueError, match="overlap"):
        formats.open_store(str(path))


def test_mo_system_dependent_strings_left_out(tmp_path):
    """A revision 1.1 file's system-dependent strings (<PRIu64> and the
    like, in their own tables after the plain ones) are left out; its plain
    strings read (#4175)."""
    plain = {b"": b"Content-Type: text/plain; charset=UTF-8\n", b"File": b"Leer"}
    keys = sorted(plain)
    n = len(keys)
    header = 12 * 4  # revision 1's header: 7 fields, then 5 for its system-dependent strings
    tables = header + 16 * n
    ids = strs = b""
    koff, voff = [], []
    for key in keys:
        koff += [len(key), len(ids)]
        ids += key + b"\0"
        voff += [len(plain[key]), len(strs)]
        strs += plain[key] + b"\0"
    base = tables
    koff = [v + (base if i % 2 else 0) for i, v in enumerate(koff)]
    voff = [v + (base + len(ids) if i % 2 else 0) for i, v in enumerate(voff)]
    # One system-dependent string, "%<PRIu64> files": two segments
    # around one system-dependent part.
    sysdep = b"PRIu64\0"
    seg_off = base + len(ids) + len(strs)
    original = b"%d files\0"
    trans = b"%d leers\0"
    strings_off = seg_off + len(sysdep)
    orig_off = strings_off + len(original)
    trans_off = orig_off + len(trans)
    rec_off = trans_off + len(trans)
    segments = struct.pack("<2I", len(sysdep), seg_off)

    def record(at, text):
        return struct.pack("<4I", at, 1, 0, 0) + struct.pack("<2I", len(text), 0xffffffff)
    data = (struct.pack("<12I", 0x950412de, 0x00010001, n, header, header + 8 * n, 0, 0,
                        1, rec_off, 1, rec_off + 8 + 24, rec_off + 8 + 24 + 4)
            + struct.pack("<%dI" % len(koff), *koff) + struct.pack("<%dI" % len(voff), *voff)
            + ids + strs + sysdep + original + trans + trans + segments
            + record(orig_off, original) + struct.pack("<I", rec_off + 8)
            + struct.pack("<I", rec_off + 8))
    path = tmp_path / "sysdep.mo"
    path.write_bytes(data)
    store = formats.open_store(str(path))
    sources = [str(unit.source) for unit in store.units if not unit.isheader()]
    assert sources == ["File"]


def test_mo_unknown_revision(tmp_path):
    """A major revision the reader doesn't know is refused (#4175)."""
    path = tmp_path / "future.mo"
    path.write_bytes(mo_bytes({b"": b"", b"File": b"Leer"}, 0x00020000))
    with pytest.raises(ValueError, match="revision 2.0"):
        formats.open_store(str(path))
