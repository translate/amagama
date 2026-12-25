#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import os
import re
import subprocess

import pytest
from click.testing import CliRunner
from translate.storage import aresource, base, jsonl10n, php, properties, tmx, xliff, xliff2, yaml

from amagama.application import amagama_server_factory
from amagama.cli import manage
from amagama.tests.test_updater import block
from amagama.updater import formats
from amagama.updater.formats import open_store
from amagama.updater.pairing import paired_store, without_ids


def read(store_class, text, **kwargs):
    store = store_class(**kwargs)
    store.parse(text.encode("utf-8"))
    return store


def pairs(store):
    return [(unit.source, unit.target) for unit in store.units]


def test_android():
    english = read(aresource.AndroidResourceFile,
                   '<resources><string name="save">Save file</string>'
                   '<string name="open">Open file</string>'
                   '<plurals name="files"><item quantity="one">%d file</item>'
                   '<item quantity="other">%d files</item></plurals></resources>')
    afrikaans = read(aresource.AndroidResourceFile,
                     '<resources><string name="save">Stoor lêer</string>'
                     '<string name="gone">Weg</string>'
                     '<plurals name="files"><item quantity="one">%d lêer</item>'
                     '<item quantity="other">%d lêers</item></plurals></resources>')
    # Untranslated "open" isn't in the translation; "gone" has no English; a
    # plural pairs by quantity.
    store = paired_store(afrikaans, english)
    assert pairs(store) == [("Save file", "Stoor lêer"), ("%d file", "%d lêer"),
                            ("%d files", "%d lêers")]
    assert store.plurals == 0


@pytest.mark.parametrize("items, expected", [
    # Russian: one pairs with one, other with other; few and many have no English.
    ('<item quantity="one">%d файл</item><item quantity="few">%d файла</item>'
     '<item quantity="many">%d файлов</item><item quantity="other">%d файла</item>',
     [("%d file", "%d файл"), ("%d files", "%d файла")]),
    # Japanese has only other.
    ('<item quantity="other">%d 個のファイル</item>', [("%d files", "%d 個のファイル")]),
    # Android escapes are read as the reader reads them; an empty form isn't paired.
    ('<item quantity="one"></item><item quantity="other">%d l\\\'eer</item>',
     [("%d files", "%d l\'eer")]),
])
def test_android_plurals_by_quantity(items, expected):
    # A string after the plural still pairs.
    english = read(aresource.AndroidResourceFile,
                   '<resources><plurals name="files"><item quantity="one">%d file</item>'
                   '<item quantity="other">%d files</item></plurals>'
                   '<string name="save">Save</string></resources>')
    translated = read(aresource.AndroidResourceFile,
                      '<resources><plurals name="files">%s</plurals>'
                      '<string name="save">Speichern</string></resources>' % items)
    store = paired_store(translated, english)
    assert pairs(store) == expected + [("Save", "Speichern")]
    assert store.plurals == 0


def symfony_xliff(lang, units):
    return ('<xliff xmlns="urn:oasis:names:tc:xliff:document:1.2" version="1.2">'
            '<file source-language="en" target-language="%s" original="messages.en.xlf"><body>%s'
            '</body></file></xliff>') % (lang, "".join(
                '<trans-unit id="%s" resname="%s"><source>%s</source><target>%s</target>'
                '</trans-unit>' % (uid, uid, uid, text) for uid, text in units))


def test_symfony_xliff():
    english = read(xliff.xlifffile, symfony_xliff("en", [("save", "Save file")]))
    bulgarian = read(xliff.xlifffile, symfony_xliff("bg", [("save", "Запиши файла")]))
    assert pairs(paired_store(bulgarian, english)) == [("Save file", "Запиши файла")]


def symfony_xliff_2(lang, units):
    return ('<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" version="2.0" srcLang="en" '
            'trgLang="%s"><file id="messages.%s">%s</file></xliff>') % (lang, lang, "".join(
                '<unit id="%s" name="%s"><segment state="translated"><source>%s</source>'
                '%s</segment></unit>' % (uid, uid, uid, "<target>%s</target>" % text if text else "")
                for uid, text in units))


def test_symfony_xliff_2():
    """Symfony's XLIFF 2.0 pairs by id as its XLIFF 1.2 does: a unit without
    a target has no text, not its id (#3979)."""
    english = read(xliff2.Xliff2File, symfony_xliff_2("en", [("save", "Save file"),
                                                               ("open", "Open")]))
    czech = read(xliff2.Xliff2File, symfony_xliff_2("cs", [("save", "Uložit soubor"),
                                                             ("open", "")]))
    assert pairs(paired_store(czech, english)) == [("Save file", "Uložit soubor")]


def test_symfony_xliff_untranslated():
    """A unit with no target isn't its id translated; nor is English with none."""
    english = read(xliff.xlifffile, symfony_xliff("en", [("save", "Save file"), ("open", "Open"),
                                                         ("quit", "")]))
    german = read(xliff.xlifffile, symfony_xliff("de", [("save", "Speichern"), ("open", ""),
                                                        ("quit", "Beenden")]))
    assert pairs(paired_store(german, english)) == [("Save file", "Speichern")]


def test_php():
    english = read(php.phpfile, "<?php\n$string['save'] = 'Save file';\n")
    afrikaans = read(php.phpfile, "<?php\n$string['save'] = 'Stoor lêer';\n")
    assert pairs(paired_store(afrikaans, english)) == [("Save file", "Stoor lêer")]


def test_joomla_ini():
    english = read(properties.propfile, 'COM_SAVE="Save file"\n', personality="joomla")
    afrikaans = read(properties.propfile, 'COM_SAVE="Stoor lêer"\n', personality="joomla")
    assert pairs(paired_store(afrikaans, english)) == [("Save file", "Stoor lêer")]


def test_json_exclude_ids():
    english = read(jsonl10n.JsonFile, '{"@metadata": {"authors": ["A"]}, "save": "Save file"}')
    afrikaans = read(jsonl10n.JsonFile, '{"@metadata": {"authors": ["B"]}, "save": "Stoor lêer"}')
    assert pairs(paired_store(afrikaans, english, ["@metadata*"])) == [("Save file", "Stoor lêer")]


def test_language_in_ids():
    english = read(jsonl10n.JsonFile, '{"main": {"en": {"identity": {"language": "en"}, '
                   '"names": {"de": "German", "af": "Afrikaans"}}}}')
    afrikaans = read(jsonl10n.JsonFile, '{"main": {"af": {"identity": {"language": "af"}, '
                     '"names": {"de": "Duits", "af": "Afrikaans"}}}}')
    # Without it, no id matches.
    assert pairs(paired_store(afrikaans, english)) == []
    assert pairs(paired_store(afrikaans, english, ["main.*.identity.*"], True)) == [
        ("German", "Duits"), ("Afrikaans", "Afrikaans")]


def test_language_in_ids_rails_and_none():
    english = read(jsonl10n.JsonFile, '{"en-GB": {"save": "Save"}}')
    afrikaans = read(jsonl10n.JsonFile, '{"af": {"save": "Stoor"}}')
    assert pairs(paired_store(afrikaans, english, (), True)) == [("Save", "Stoor")]
    # No segment names English in every id: ids are matched as they are.
    english = read(jsonl10n.JsonFile, '{"save": "Save", "open": "Open"}')
    afrikaans = read(jsonl10n.JsonFile, '{"save": "Stoor"}')
    assert pairs(paired_store(afrikaans, english, (), True)) == [("Save", "Stoor")]
    assert pairs(paired_store(afrikaans, read(jsonl10n.JsonFile, '{}'), (), True)) == []


def test_signal_descriptions():
    english = read(jsonl10n.JsonFile,
                   '{"save": {"messageformat": "Save file", "description": "Button"}}')
    afrikaans = read(jsonl10n.JsonFile,
                     '{"save": {"messageformat": "Stoor lêer", "description": "Button"}}')
    assert pairs(paired_store(afrikaans, english, ["*.description"])) == [
        ("Save file", "Stoor lêer")]


def test_same_as_english_kept():
    english = read(jsonl10n.JsonFile, '{"ok": "OK"}')
    afrikaans = read(jsonl10n.JsonFile, '{"ok": "OK"}')
    assert pairs(paired_store(afrikaans, english)) == [("OK", "OK")]


@pytest.mark.parametrize("text", ['{"save": ""}', '{}'])
def test_empty(text):
    english = read(jsonl10n.JsonFile, '{"save": "Save file"}')
    assert pairs(paired_store(read(jsonl10n.JsonFile, text), english)) == []


def test_units_import_as_translated():
    english = read(jsonl10n.JsonFile, '{"save": "Save file"}')
    afrikaans = read(jsonl10n.JsonFile, '{"save": "Stoor lêer"}')
    unit = paired_store(afrikaans, english).units[0]
    assert unit.istranslatable() and unit.istranslated()


def git_repo(path, files):
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org",
                        "-C", str(path)] + list(args), check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "l10n")
    return path.as_uri()


@pytest.fixture
def update(amagama_config, tmp_path):
    def update(sources):
        path = tmp_path / "sources.toml"
        path.write_text(sources)
        amagama_config(UPDATER_SOURCES=str(path), UPDATER_CACHE_DIR=str(tmp_path / "cache"),
                       UPDATER_WORKERS=1)
        return CliRunner().invoke(manage, ("update", "-s", "en"))
    return update


def lookup(lang, source):
    app = amagama_server_factory()
    with app.test_client() as client:
        response = client.get("/api/v1/en/%s/unit/%s" % (lang, source))
    return [c["target"] for c in response.get_json()] if response.status_code == 200 else []


def android(name, text):
    return '<resources><string name="%s">%s</string></resources>' % (name, text)


def test_update_android(update, tmp_path):
    url = git_repo(tmp_path / "repo", {
        "res/values/strings.xml": android("save", "Save file"),
        "res/values-af/strings.xml": android("save", "Stoor lêer"),
        "res/values-pt-rBR/strings.xml": android("save", "Salvar arquivo"),
        "res/values-night/strings.xml": android("save", "Save file"),
        "res/values-af-watch/strings.xml": android("save", "Stoor"),
        "res/values-en-rXC/strings.xml": android("save", "[Šåvé ƒîļé]"),
    })
    result = update(block("android", "git", url=url, format="android",
                          files=["res/values-{lang}/strings.xml"],
                          template="res/values/strings.xml"))
    assert result.exit_code == 0, result.output
    assert "Imported 2 files: 2 units (0 skipped)." in result.output
    # Its own peak memory, and a worker's (#4235).
    assert re.search(r"\nPeak memory: \d+ MB, the largest child \d+ MB\.\n\Z", result.output)
    assert lookup("af", "Save file") == ["Stoor lêer"]
    assert lookup("pt_BR", "Save file") == ["Salvar arquivo"]
    assert lookup("en_XC", "Save file") == []


def test_update_android_outside_values(update, tmp_path):
    """Android-format files under plain codes, not values- directories,
    are languages however their code is written (#3970)."""
    url = git_repo(tmp_path / "repo", {
        "i18n/moko-resources/base/strings.xml": android("save", "Save file"),
        "i18n/moko-resources/af-ZA/strings.xml": android("save", "Stoor lêer"),
        "i18n/moko-resources/pt-BR/strings.xml": android("save", "Salvar arquivo"),
        "i18n/moko-resources/de/strings.xml": android("save", "Datei speichern"),
    })
    result = update(block("moko", "git", url=url, format="android",
                          files=["i18n/moko-resources/{lang}/strings.xml"],
                          template="i18n/moko-resources/base/strings.xml"))
    assert result.exit_code == 0, result.output
    assert "Imported 3 files: 3 units (0 skipped)." in result.output
    assert lookup("af", "Save file") == ["Stoor lêer"]
    assert lookup("pt_BR", "Save file") == ["Salvar arquivo"]


def test_update_android_values_more_qualifiers(update, tmp_path):
    """A values- directory with qualifiers after the language still checks
    the language's (#3970)."""
    url = git_repo(tmp_path / "repo", {
        "res/values-v29/strings.xml": android("save", "Save file"),
        "res/values-af-v29/strings.xml": android("save", "Stoor lêer"),
        "res/values-en-rXC-v29/strings.xml": android("save", "[Šåvé ƒîļé]"),
    })
    result = update(block("android", "git", url=url, format="android",
                          files=["res/values-{lang}-v29/strings.xml"],
                          template="res/values-v29/strings.xml"))
    assert result.exit_code == 0, result.output
    assert "Imported 1 files: 1 units (0 skipped)." in result.output
    assert lookup("en_XC", "Save file") == []


def test_update_android_plurals(update, tmp_path):
    plurals = ('<resources><plurals name="files"><item quantity="one">%s</item>'
               '<item quantity="other">%s</item></plurals></resources>')
    url = git_repo(tmp_path / "repo", {
        "res/values/plurals.xml": plurals % ("%d file", "%d files"),
        "res/values-af/plurals.xml": plurals % ("%d lêer", "%d lêers"),
    })
    result = update(block("android", "git", url=url, format="android",
                          files=["res/values-{lang}/plurals.xml"],
                          template="res/values/plurals.xml"))
    assert result.exit_code == 0, result.output
    assert "Imported 1 files: 2 units (0 skipped)." in result.output
    # The exact form first; the other one matches too, less closely.
    assert lookup("af", "%d files") == ["%d lêers", "%d lêer"]


def test_update_js_module(update, tmp_path):
    """TypeScript modules, their English the template (#3845)."""
    url = git_repo(tmp_path / "repo", {
        "src/lang/en.ts": "export const lang = {\n  save: 'Save file',\n"
                          "  menu: {open: 'Open'},\n};\n",
        "src/lang/af.ts": "export const lang = {\n  save: 'Stoor lêer',\n"
                          "  menu: {open: false},\n};\n",
        "src/lang/de.ts": "export const lang = {save: t('Datei speichern')};\n",
    })
    result = update(block("ts", "git", url=url, format="js-module",
                          files=["src/lang/{lang}.ts"], template="src/lang/en.ts"))
    assert result.exit_code == 0, result.output
    assert "Imported 1 files: 1 units (0 skipped)." in result.output
    assert "Couldn't read 1 files" in result.output
    assert lookup("af", "Save file") == ["Stoor lêer"]
    assert lookup("af", "Open") == []


def test_update_symfony_xliff(update, tmp_path):
    url = git_repo(tmp_path / "repo", {
        "translations/messages.en.xlf": symfony_xliff("en", [("save", "Save file")]),
        "translations/messages.bg.xlf": symfony_xliff("bg", [("save", "Запиши файла")]),
    })
    result = update(block("kimai", "git", url=url, format="xliff-monolingual",
                          files=["translations/messages.{lang}.xlf"],
                          template="translations/messages.en.xlf"))
    assert result.exit_code == 0, result.output
    assert lookup("bg", "Save file") == ["Запиши файла"]
    assert lookup("bg", "save") == []


def test_update_json_template_among_files(update, tmp_path):
    url = git_repo(tmp_path / "repo", {
        "i18n/en.json": '{"@metadata": {"authors": ["A"]}, "save": "Save file"}',
        "i18n/af.json": '{"@metadata": {"authors": ["B"]}, "save": "Stoor lêer"}',
        "i18n/qqq.json": '{"save": "Label of the save button"}',
    })
    result = update(block("wiki", "git", url=url, format="json", files=["i18n/{lang}.json"],
                          exclude=["i18n/qqq.json"], template="i18n/en.json",
                          exclude_ids=["@metadata*"]))
    assert result.exit_code == 0, result.output
    # en.json is the template, not an import of its own.
    assert "Imported 1 files: 1 units (0 skipped)." in result.output
    assert lookup("af", "Save file") == ["Stoor lêer"]


def test_update_language_in_ids(update, tmp_path):
    url = git_repo(tmp_path / "repo", {
        "main/en/names.json": '{"main": {"en": {"names": {"de": "German"}}}}',
        "main/af/names.json": '{"main": {"af": {"names": {"de": "Duits"}}}}',
    })
    result = update(block("cldr", "git", url=url, format="json", files=["main/{lang}/names.json"],
                          template="main/en/names.json", language_in_ids=True))
    assert result.exit_code == 0, result.output
    assert lookup("af", "German") == ["Duits"]


def test_update_missing_template(update, tmp_path):
    url = git_repo(tmp_path / "repo", {
        "en/moodle.php": "<?php\n$string['save'] = 'Save file';\n",
        "af/moodle.php": "<?php\n$string['save'] = 'Stoor lêer';\n",
        "af/extra.php": "<?php\n$string['x'] = 'Ekstra';\n",
    })
    result = update(block("moodle", "git", url=url, format="php", files=["{lang}/*.php"],
                          template="en/*.php"))
    assert result.exit_code == 0, result.output
    # Left out when fetched, rather than failing to read later.
    assert "No English template in moodle, skipped: af/extra.php" in result.output
    assert "Couldn't read" not in result.output
    assert lookup("af", "Save file") == ["Stoor lêer"]


def test_bilingual_exclude_ids():
    store = read(tmx.tmxfile,
                 '<tmx version="1.4"><header srclang="en"/><body>'
                 '<tu tuid="app:save"><tuv xml:lang="en"><seg>Save file</seg></tuv>'
                 '<tuv xml:lang="af"><seg>Stoor lêer</seg></tuv></tu>'
                 '<tu tuid="site:blog"><tuv xml:lang="en"><seg>Read the blog</seg></tuv>'
                 '<tuv xml:lang="af"><seg>Lees die blog</seg></tuv></tu></body></tmx>')
    assert pairs(without_ids(store, ["site:*"])) == [("Save file", "Stoor lêer")]


def test_template_reread_when_changed(tmp_path):
    from amagama.updater.pipeline import template_store
    path = tmp_path / "en.json"
    path.write_text('{"save": "Save"}')
    assert [u.target or u.source for u in template_store(str(path), "json").units] == ["Save"]
    path.write_text('{"save": "Save file", "open": "Open"}')
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10**9))
    assert [u.target or u.source for u in template_store(str(path), "json").units] == [
        "Save file", "Open"]


def opened(tmp_path, name, format, text):
    path = tmp_path / name
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return open_store(str(path), format)


def test_rails_yaml(tmp_path):
    english = opened(tmp_path, "en.yml", "ruby-yaml",
                     "en:\n  site:\n    save: Save file\n    edits:\n      one: 1 edit\n"
                     "      other: '%{count} edits'\n")
    afrikaans = opened(tmp_path, "af.yml", "ruby-yaml",
                       "af:\n  site:\n    save: Stoor lêer\n    edits:\n      one: 1 wysiging\n"
                       "      other: '%{count} wysigings'\n")
    store = paired_store(afrikaans, english)
    assert pairs(store) == [("Save file", "Stoor lêer")]
    assert store.plurals == 1


def test_yaml(tmp_path):
    english = opened(tmp_path, "app.desktop.yaml", "yaml", "Desktop Entry:\n  Name: Files\n")
    afrikaans = opened(tmp_path, "app_af.desktop.yaml", "yaml", "Desktop Entry:\n  Name: Lêers\n")
    assert pairs(paired_store(afrikaans, english)) == [("Files", "Lêers")]


@pytest.mark.parametrize("format", ["yaml", "ruby-yaml"])
def test_big_yaml(tmp_path, format):
    text = "en:\n" + "".join("  k%d: Text %d\n" % (i, i) for i in range(20001))
    assert len(opened(tmp_path, "en.yml", format, text).units) == 20001


def test_yaml_aliases_still_bounded(tmp_path):
    text = 'a: &a ["x", "x", "x", "x", "x", "x", "x", "x", "x"]\n'
    for level in "bcdefgh":
        text += "%s: &%s [%s]\n" % (level, level, ", ".join(["*" + chr(ord(level) - 1)] * 9))
    with pytest.raises(base.ParseError, match="unit extraction limit"):
        opened(tmp_path, "en.yml", "yaml", text)


def test_yaml_limits_passed_on(tmp_path, monkeypatch):
    """A reader passing the limits on in **kwargs, as Translate Toolkit
    3.21.0's RubyYAMLFile does to YAMLFile, gets them (#3879)."""
    taken = {}

    class Parent(yaml.YAMLFile):
        def __init__(self, inputfile=None, max_yaml_units=None, max_yaml_nodes=None):
            taken.update(units=max_yaml_units, nodes=max_yaml_nodes)
            super().__init__(inputfile)

    class Child(Parent):
        def __init__(self, inputfile=None, *, targetlanguage=None, **kwargs):
            super().__init__(inputfile, **kwargs)
    monkeypatch.setattr(yaml, "RubyYAMLFile", Child)
    opened(tmp_path, "en.yml", "ruby-yaml", "en:\n  a: Text\n")
    assert taken == {"units": formats.YAML_LIMITS["max_yaml_units"],
                     "nodes": formats.YAML_LIMITS["max_yaml_nodes"]}


def test_yaml_limits_left_out_where_not_taken(tmp_path, monkeypatch):
    # Translate Toolkit before 3.20.2: no limits, and nothing passed on.
    class YAMLFile(yaml.YAMLFile):
        def __init__(self, inputfile=None):
            super().__init__(inputfile)
    monkeypatch.setattr(yaml, "YAMLFile", YAMLFile)
    assert [unit.source for unit in opened(tmp_path, "en.yml", "yaml", "a: Text\n").units] == [
        "Text"]


@pytest.mark.parametrize("value", ["3", "true", "0.5", ".inf", "2020-01-01",
                                   "2020-01-01T10:00:00Z", "!!binary aGVsbG8="])
def test_yaml_other_values_left_out(tmp_path, value):
    store = opened(tmp_path, "af.yml", "yaml", "title: Lêers\nvalue: %s\n" % value)
    assert [unit.source for unit in store.units] == ["Lêers"]


@pytest.mark.parametrize("value", ["3", "0.5", "2020-01-01", "!!binary aGVsbG8="])
def test_ruby_yaml_plural_of_other_values_left_out(tmp_path, value):
    """Only a plural whose forms are all text is read; the rest of the file still is."""
    store = opened(tmp_path, "af.yml", "ruby-yaml",
                   "af:\n  files:\n    one: '%%{count} lêer'\n    other: '%%{count} lêers'\n"
                   "  size:\n    one: '1'\n    other: %s\n  title: Lêers\n" % value)
    assert [str(unit.source) for unit in store.units] == ["%{count} lêer", "Lêers"]


def test_xwiki_properties(tmp_path):
    english = opened(tmp_path, "ApplicationResources.properties", "xwiki-properties",
                     "core.save=Save ''{0}''\n")
    russian = opened(tmp_path, "ApplicationResources_ru.properties", "xwiki-properties",
                     b"core.save=\\u0421\\u043e\\u0445\\u0440\\u0430\\u043d\\u0438\\u0442\\u044c"
                     b" ''{0}''\n")
    assert pairs(paired_store(russian, english)) == [("Save '{0}'", "Сохранить '{0}'")]


def xwiki_page(language, content):
    return ('<?xml version="1.1" encoding="UTF-8"?>\n<xwikidoc locale="%s"><translation>1'
            '</translation><language>%s</language><title/><content>%s\n</content></xwikidoc>\n'
            % (language, language, content))


def test_xwiki_page(tmp_path):
    english = opened(tmp_path, "Translations.xml", "xwiki-page",
                     xwiki_page("", "tour.next=Next step"))
    french = opened(tmp_path, "Translations.fr.xml", "xwiki-page",
                    xwiki_page("fr", "tour.next=Étape suivante"))
    assert pairs(paired_store(french, english)) == [("Next step", "Étape suivante")]


STRINGS = ('/* Shown on the save button. */\n'
           '"save" = "%s";\n'
           '// A line comment.\n'
           '"quote" = "%s";\n')


@pytest.mark.parametrize("encoding, bom", [
    ("utf-8", b""), ("utf-8", b"\xef\xbb\xbf"), ("utf-16-le", b"\xff\xfe"),
    ("utf-16-be", b"\xfe\xff"), ("utf-16-le", b""), ("utf-16-be", b"")])
def test_strings_encodings(tmp_path, encoding, bom):
    path = tmp_path / "Localizable.strings"
    path.write_bytes(bom + (STRINGS % ("Сохранить файл", 'Скажи \\"да\\"\\nсейчас'))
                     .encode(encoding))
    store = open_store(str(path), "strings")
    assert [(unit.getid(), str(unit.source)) for unit in store.units] == [
        ("save", "Сохранить файл"), ("quote", 'Скажи "да"\nсейчас')]


def test_strings_paired(tmp_path):
    english, german = tmp_path / "en.strings", tmp_path / "de.strings"
    english.write_text(STRINGS % ("Save file", "Open") + '"untranslated" = "Close";\n',
                       encoding="utf-8")
    german.write_text(STRINGS % ("Datei speichern", "Öffnen") + '"gone" = "Weg";\n',
                      encoding="utf-8")
    # "gone" has no English; "untranslated" isn't in the translation.
    assert pairs(paired_store(open_store(str(german), "strings"),
                              open_store(str(english), "strings"))) == [
        ("Save file", "Datei speichern"), ("Open", "Öffnen")]


def test_update_strings(update, tmp_path):
    repo = tmp_path / "repo"
    (repo / "App/de.lproj").mkdir(parents=True)
    (repo / "App/de.lproj/Localizable.strings").write_bytes(
        b"\xff\xfe" + (STRINGS % ("Datei speichern", "Öffnen")).encode("utf-16-le"))
    url = git_repo(repo, {
        "App/Base.lproj/Localizable.strings": STRINGS % ("Save file", "Open"),
        "App/en.lproj/Localizable.strings": STRINGS % ("Save file", "Open"),
        "App/zh-Hans.lproj/Localizable.strings": STRINGS % ("保存文件", "打开"),
        "App/pt-BR.lproj/Localizable.strings": STRINGS % ("Salvar arquivo", "Abrir"),
        "App/sr-Latn.lproj/Localizable.strings": STRINGS % ("Sačuvaj datoteku", "Otvori"),
    })
    result = update(block("app", "git", url=url, format="strings",
                          files=["App/{lang}.lproj/Localizable.strings"],
                          template="App/Base.lproj/Localizable.strings"))
    assert result.exit_code == 0, result.output
    # Base.lproj is the template, and en.lproj English too.
    assert "Imported 4 files: 8 units (0 skipped)." in result.output
    assert lookup("de", "Save file") == ["Datei speichern"]
    assert lookup("zh_CN", "Save file") == ["保存文件"]
    assert lookup("pt_BR", "Open") == ["Abrir"]
    assert lookup("sr@latin", "Open") == ["Otvori"]
    assert lookup("en", "Save file") == []


def test_plural_then_string_other_format():
    """A plural of a format that isn't paired is skipped, and the strings
    after it still pair."""
    english = read(jsonl10n.I18NextV4File,
                   '{"files_one": "%d file", "files_other": "%d files", "save": "Save"}')
    german = read(jsonl10n.I18NextV4File,
                  '{"files_one": "%d Datei", "files_other": "%d Dateien", "save": "Speichern"}')
    store = paired_store(german, english)
    assert pairs(store) == [("Save", "Speichern")]
    assert store.plurals == 1


def test_json_keyed_by_english():
    """JSON keyed by its English with empty English values (#3851): the key
    is the English, if it reads as text, not an id."""
    english = read(jsonl10n.JsonFile, '{"Static gain.": "", "\\n{} of {}:\\n": "", " Open": "", '
                                      '"  ": "", "app.title": "", "save_button": "", '
                                      '"nested": {"Open it": ""}}')
    french = read(jsonl10n.JsonFile, '{"Static gain.": "Gain statique.", "\\n{} of {}:\\n": '
                                     '"\\n{} sur {}:\\n", " Open": " Ouvrir", "  ": "x", '
                                     '"app.title": "Titre", "save_button": "Enregistrer", '
                                     '"nested": {"Open it": "Ouvrez"}}')
    # White space only at an end reads as text too; a key of only white space doesn't.
    assert pairs(paired_store(french, english)) == [
        ("Static gain.", "Gain statique."), ("\n{} of {}:\n", "\n{} sur {}:\n"),
        (" Open", " Ouvrir")]
