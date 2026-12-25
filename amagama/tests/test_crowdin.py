#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import subprocess

import pytest

from amagama.updater import crowdin, repositories
from amagama.updater.generate import Names, identity, toml
from amagama.updater.sources import load_sources

CONFIG = """\
base_path: .
preserve_hierarchy: true
files:
  - source: /po/app.pot
    translation: /po/%two_letters_code%.po
    languages_mapping:
      two_letters_code:
        pt-BR: pt_BR
        nb: no
  - source: /res/values/strings.xml
    translation: /res/values-%android_code%/%original_file_name%
  - source: ./web\\\\locale\\\\en\\\\*.json
    translation: /web/locale/%locale%/%file_name%.%file_extension%
"""

TREE = ["po/app.pot", "po/af.po", "po/no.po", "res/values/strings.xml",
        "res/values-af/strings.xml", "web/locale/en/app.json", "web/locale/af/app.json",
        "crowdin.yml"]


def test_files():
    found, skipped = crowdin.files(CONFIG, "sub")
    assert skipped == {}
    assert found == [
        {"name": "app", "mask": "sub/po/{lang}.po", "format": "po", "template": None,
         "source": "sub/po/app.pot", "languages": {"no": "nb"}},
        {"name": "strings", "mask": "sub/res/values-{lang}/strings.xml", "format": "android",
         "template": "sub/res/values/strings.xml", "source": None, "languages": {}},
        # ./ and backslashes are paths; the source's * stays in its translations.
        {"name": "locale", "mask": "sub/web/locale/{lang}/*.json", "format": "json",
         "template": "sub/web/locale/en/*.json", "source": None, "languages": {}}]


@pytest.mark.parametrize("translation, source, expected", [
    ("/%two_letters_code%/LC_MESSAGES/%file_name%.po", "app.pot", "{lang}/LC_MESSAGES/app.po"),
    # The source's directory, so this source's translations sit beside it.
    ("%original_path%/%locale%/%original_file_name%", "src/*.json", "src/{lang}/*.json"),
    ("/mac/%osx_code%/Main.strings", "mac/en.lproj/Main.strings", "mac/{lang}.lproj/Main.strings"),
    # A second language placeholder is the same code.
    ("/%locale%/%locale_with_underscore%.json", "en.json", "{lang}/*.json"),
])
def test_mask(translation, source, expected):
    assert crowdin.mask(translation, source)[0] == expected


@pytest.mark.parametrize("translation, reason", [
    ("/%language%/app.json", "placeholder %language%"),
    ("/en/app.json", "translation without a language"),
])
def test_mask_left_out(translation, reason):
    assert crowdin.mask(translation, "app.json") == (None, reason)


def test_languages():
    mapping = {"osx_code": {"zh-Hans": "zh-Hans.lproj", "pt-BR": "pt-PT.lproj"},
               "locale": {"es-ES": "es"}}
    # Only the codes that wouldn't otherwise be Crowdin's language.
    assert crowdin._languages(mapping, "osx_code") == {"pt-PT": "pt_BR"}
    assert crowdin._languages(mapping, "two_letters_code") == {}
    assert crowdin._languages("not a mapping", "locale") == {}


@pytest.mark.parametrize("config, reason", [
    ("files: [{source: a.json}]", "file without source or translation"),
    ("files: [{source: a.stringsdict, translation: '%locale%/a.stringsdict'}]",
     "type .stringsdict"),
    ("files: [{source: a.yml, translation: '%locale%/a.yml', type: yaml}]", "type yaml"),
    ("files: [{source: a.json, translation: '%language%.json'}]", "placeholder %language%"),
])
def test_files_skipped(config, reason):
    assert crowdin.files(config) == ([], {reason: 1})


def test_files_strings():
    config = ("files:\n  - source: /App/en.lproj/Localizable.strings\n"
              "    translation: /App/%osx_code%/%original_file_name%\n"
              "  - source: /App/en.lproj/Main.txt\n    type: macosx\n"
              "    translation: /App/%osx_code%/Main.txt\n")
    assert [(f["mask"], f["format"], f["template"]) for f in crowdin.files(config)[0]] == [
        ("App/{lang}.lproj/Localizable.strings", "strings", "App/en.lproj/Localizable.strings"),
        ("App/{lang}.lproj/Main.txt", "strings", "App/en.lproj/Main.txt")]


@pytest.mark.parametrize("config", ["files: [", "project_id: 1", "files: nothing"])
def test_files_unreadable(config):
    assert crowdin.files(config) == ([], {"unreadable crowdin.yml": 1})


def test_files_type_and_base_path():
    config = ("base_path: app\nfiles:\n  - source: /i18n/en.txt\n    type: json\n"
              "    translation: /i18n/%two_letters_code%.txt\n")
    [found], _ = crowdin.files(config, "client")
    assert (found["mask"], found["format"], found["template"]) == (
        "client/app/i18n/{lang}.txt", "json", "client/app/i18n/en.txt")


def test_files_android_type_compose():
    """Crowdin has no Compose type: an Android one on Compose's resources
    is Compose's (#4074)."""
    config = ("files:\n"
              "  - source: /common/src/commonMain/composeResources/values/*.xml\n"
              "    translation: /common/src/commonMain/composeResources/values-%android_code%/"
              "%original_file_name%\n    type: android\n"
              "  - source: /app/src/main/res/values/strings.xml\n"
              "    translation: /app/src/main/res/values-%android_code%/strings.xml\n"
              "    type: android\n")
    found, _ = crowdin.files(config)
    assert [(f["mask"], f["format"]) for f in found] == [
        ("common/src/commonMain/composeResources/values-{lang}/*.xml", "compose"),
        ("app/src/main/res/values-{lang}/strings.xml", "android")]


def test_configs():
    assert crowdin.configs(["crowdin.yml", "a/crowdin.yaml", ".crowdin.yml", "a/.crowdin.yml",
                            "vendor/x/crowdin.yml", "crowdin.yml.bak", "mycrowdin.yml"]) == [
        "crowdin.yml", "a/crowdin.yaml", ".crowdin.yml", "a/.crowdin.yml"]


def generated(repositories, **kwargs):
    trees = {"https://github.com/org/app": (TREE, {"crowdin.yml": CONFIG})}
    trees.update(kwargs.pop("trees", {}))
    return crowdin.blocks(repositories, "crowdin", pause=0, read=trees.get, **kwargs)


def test_blocks():
    found, skipped = generated(["https://github.com/org/app"])
    assert found == [
        {"name": "crowdin-app", "title": "app", "source": "git", "url": "https://github.com/org/app",
         "files": ["po/{lang}.po"], "sparse": ["po/*.po"], "languages": {"no": "nb"}},
        {"name": "crowdin-app-strings", "title": "app", "source": "git",
         "url": "https://github.com/org/app", "files": ["res/values-{lang}/strings.xml"],
         "sparse": ["res/values-*/strings.xml", "res/values/strings.xml"], "format": "android",
         "template": "res/values/strings.xml"},
        {"name": "crowdin-app-locale", "title": "app", "source": "git",
         "url": "https://github.com/org/app",
         "files": ["web/locale/{lang}/*.json"],
         "sparse": ["web/locale/*/*.json", "web/locale/en/*.json"],
         "format": "json", "template": "web/locale/en/*.json"}]
    assert skipped == {}


def test_blocks_round_trip(tmp_path):
    found, _ = generated(["https://github.com/org/app"])
    path = tmp_path / "c.toml"
    path.write_text(toml(found, "Generated"), encoding="utf-8")
    assert [b.name for b in load_sources(str(path))] == [
        "crowdin-app", "crowdin-app-strings", "crowdin-app-locale"]


def test_blocks_skipped():
    stale = "files: [{source: /locale/*.po, translation: '/locale/%two_letters_code%/%original_file_name%'}]"
    found, skipped = generated(
        ["https://github.com/org/app", "https://git.example/gone", "https://git.example/plain",
         "https://git.example/stale", "https://git.example/broken"],
        covered=["https://github.com/org/app.git"],
        trees={"https://git.example/plain": (["po/af.po"], {}),
               "https://git.example/stale": (["README"], {"crowdin.yml": stale}),
               "https://git.example/broken": (["po/af.po"], {"crowdin.yml": None})})
    assert found == []
    assert skipped == {("repositories", "imported by another block"): 1,
                       ("repositories", "not found"): 1, ("repositories", "no crowdin.yml"): 1,
                       ("files", "translation matches nothing"): 1,
                       ("files", "unreadable crowdin.yml"): 1}


def test_blocks_source_excluded():
    config = "files: [{source: /po/en.po, translation: '/po/%two_letters_code%.po'}]"
    found, _ = generated(["https://git.example/o/tool"], trees={
        "https://git.example/o/tool": (["po/en.po", "po/af.po"], {"crowdin.yml": config})})
    assert [(b["files"], b["exclude"]) for b in found] == [(["po/{lang}.po"], ["po/en.po"])]


def test_blocks_names_kept():
    previous = {identity("https://github.com/org/app", None, "res/values/strings.xml", False, None):
                "crowdin-mine"}
    found, _ = generated(["https://github.com/org/app"], names=Names(previous=previous))
    assert [b["name"] for b in found] == ["crowdin-app", "crowdin-mine", "crowdin-app-locale"]


def test_blocks_source_not_english():
    # Twitter-UI-Customizer's source is i18n/ja.json: a monolingual file
    # takes the English one as its template (#3935).
    japanese = "files: [{source: /i18n/ja.json, translation: '/i18n/%two_letters_code%.json'}]"
    # Shioru's is Thai, with no English file: left out.
    thai = ("files: [{source: /locales/th/translation.json, "
            "translation: '/locales/%two_letters_code%/translation.json'}]")
    # A bilingual file's msgids are the source's language: left out.
    chinese = ("files: [{source: /po/zh_CN.po, translation: '/po/%locale_with_underscore%.po', "
               "type: gettext}]")
    # A source named dev (Dera's code) isn't Dera.
    dev = "files: [{source: /locales/app.dev.po, translation: '/locales/app.%locale%.po'}]"
    found, skipped = generated(
        ["https://git.example/o/ja", "https://git.example/o/th", "https://git.example/o/zh",
         "https://git.example/o/dev"], trees={
            "https://git.example/o/ja": (["i18n/ja.json", "i18n/en-US.json", "i18n/en.json",
                                          "i18n/de.json"], {"crowdin.yml": japanese}),
            "https://git.example/o/th": (["locales/th/translation.json",
                                          "locales/de/translation.json"], {"crowdin.yml": thai}),
            "https://git.example/o/zh": (["po/zh_CN.po", "po/en.po"], {"crowdin.yml": chinese}),
            "https://git.example/o/dev": (["locales/app.dev.po", "locales/app.de.po"],
                                          {"crowdin.yml": dev})})
    assert [(b["name"], b["files"], b.get("template")) for b in found] == [
        ("crowdin-ja-en", ["i18n/{lang}.json"], "i18n/en.json"),
        ("crowdin-dev", ["locales/app.{lang}.po"], None)]
    assert skipped == {("files", "source not English"): 2}


@pytest.mark.parametrize("source, paths, expected", [
    # English, or no language in its path: kept.
    ("i18n/en.json", [], "i18n/en.json"),
    ("i18n/en-GB.json", [], "i18n/en-GB.json"),
    ("i18n/strings.json", [], "i18n/strings.json"),
    # Mapped by the project: Crowdin's code for the path's.
    ("i18n/british.json", [], "i18n/british.json"),
    # The plain English file first, a glob's too.
    ("i18n/ja.json", ["i18n/en_US.json", "i18n/en.json"], "i18n/en.json"),
    ("i18n/ja.json", ["i18n/en_US.json"], "i18n/en_US.json"),
    ("i18n/ja.json", ["i18n/de.json"], None),
])
def test_english_source(source, paths, expected):
    found = {"name": "x", "mask": "i18n/{lang}.json", "format": "json", "template": source,
             "source": None, "languages": {"british": "en_GB"}}
    english = crowdin.english_source(found, paths + [source])
    assert (english and english["template"]) == expected


def test_english_source_glob():
    found = {"name": "Strings", "mask": "Strings/{lang}.lproj/*.strings", "format": "strings",
             "template": "Strings/ja.lproj/*.strings", "source": None, "languages": {}}
    english = crowdin.english_source(found, ["Strings/ja.lproj/A.strings",
                                             "Strings/en.lproj/A.strings"])
    assert english["template"] == "Strings/en.lproj/*.strings"


@pytest.fixture
def crowdin_repository(tmp_path):
    """A local repository translated on Crowdin, with a vendored copy."""
    repo = tmp_path / "repo"
    for directory in ("po", "vendor/lib"):
        (repo / directory).mkdir(parents=True)
    (repo / "crowdin.yml").write_text("files: [{source: /po/app.pot, "
                                      "translation: '/po/%two_letters_code%.po'}]\n")
    (repo / "vendor/lib/crowdin.yml").write_text("files: []\n")
    (repo / "po/app.pot").write_text("pot")
    # A translation, as the check against the repository reads (#4106).
    (repo / "po/af.po").write_text('msgid "File"\nmsgstr "L\u00eaer"\n')
    subprocess.run(["sh", "-c", "git init -q -b main && git add . && git -c user.name=t "
                    "-c user.email=t@example.org commit -q -m crowdin"], cwd=repo, check=True)
    return repo.as_uri()


def test_repository(crowdin_repository, tmp_path):
    paths, texts, xml = crowdin.repository(crowdin_repository)
    assert list(texts) == ["crowdin.yml"]
    assert "po/af.po" in paths
    assert xml == {}
    assert crowdin.repository((tmp_path / "nothing").as_uri()) is None


# N-Zik's layout: Android string resources outside values*/, with no type.
XML_CONFIG = """files:
  - source: /app/localization/source/*.xml
    translation: /app/localization/translations/%two_letters_code%/%original_file_name%
  - source: /app/layout/*.xml
    translation: /app/layout-%two_letters_code%/%original_file_name%
"""


def test_typeless_xml():
    assert crowdin.typeless_xml(XML_CONFIG) == ["app/localization/source/*.xml",
                                                "app/layout/*.xml"]
    assert crowdin.typeless_xml("files: [{source: /res/values/strings.xml, "
                                "translation: '/res/values-%android_code%/strings.xml'}]") == []


def test_files_typeless_xml():
    xml = {"app/localization/source/*.xml": "android", "app/layout/*.xml": None}
    found, skipped = crowdin.files(XML_CONFIG, xml=xml)
    assert [(f["mask"], f["format"], f["template"]) for f in found] == [
        ("app/localization/translations/{lang}/*.xml", "android",
         "app/localization/source/*.xml")]
    assert skipped == {"type .xml": 1}
    assert crowdin.files(XML_CONFIG)[1] == {"type .xml": 2}


@pytest.mark.parametrize("text, expected", [
    ('<?xml version="1.0" encoding="utf-8"?>\n<resources>\n<string name="a">A</string>',
     "android"),
    ("\ufeff<!-- Strings -->\n<resources xmlns:tools=\"t\">", "android"),
    ("<resources/>", "android"),
    ('<?xml version="1.0"?>\n<?xml-stylesheet href="s.xsl"?>\n<!DOCTYPE resources>\n<resources>',
     "android"),
    ('<?xml version="1.0"?>\n<LinearLayout>', None),
    ("<resourcesx>", None),
])
def test_xml_format(tmp_path, monkeypatch, text, expected):
    monkeypatch.setattr(repositories, "read_file", lambda directory, path: text)
    assert crowdin.xml_format(str(tmp_path), "src/*.xml", ["README", "src/a.xml"]) == expected
    assert crowdin.xml_format(str(tmp_path), "src/*.xml", ["README"]) is None


@pytest.mark.parametrize("text, expected", [
    ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE TS>\n<TS version="2.1" language="de">',
     "ts"),
    ("\ufeff<!DOCTYPE TS><TS>", "ts"),
    ('<TS version="2.0">', "ts"),
    ('<?xml version="1.0"?>\n<!-- Generated by lupdate -->\n<TS version="2.1">', "ts"),
    ('<?xml version="1.0"?>\n<resources>', None),
    ("export default {\n  save: 'Speichern',\n};\n", "js-module"),
    ("export const lang = {save: 'Speichern'};", "js-module"),
    ("import type { Messages } from './en';\n", None),
    ("export default {save: t('Speichern')};", None),
])
def test_ts_format(tmp_path, monkeypatch, text, expected):
    """A .ts source is Qt Linguist's or a TypeScript module (#3845)."""
    monkeypatch.setattr(repositories, "read_file", lambda directory, path: text)
    assert crowdin.xml_format(str(tmp_path), "src/i18n/en.ts", ["src/i18n/en.ts"]) == expected
    # A .js one only a JavaScript module.
    js = "js-module" if expected == "js-module" else None
    assert crowdin.xml_format(str(tmp_path), "src/i18n/en.js", ["src/i18n/en.js"]) == js


def test_files_typescript():
    config = "files: [{source: /src/lang/en.ts, translation: '/src/lang/%two_letters_code%.ts'}]"
    assert crowdin.typeless_xml(config) == ["src/lang/en.ts"]
    found, skipped = crowdin.files(config, xml={"src/lang/en.ts": None})
    assert (found, skipped) == ([], {"type .ts": 1})
    # A TypeScript module: its English is the template (#3845).
    [entry] = crowdin.files(config, xml={"src/lang/en.ts": "js-module"})[0]
    assert (entry["format"], entry["template"]) == ("js-module", "src/lang/en.ts")
    # A JavaScript one too; not read from a repository, left out.
    js = config.replace(".ts", ".js")
    assert crowdin.typeless_xml(js) == ["src/lang/en.js"]
    [entry] = crowdin.files(js, xml={"src/lang/en.js": "js-module"})[0]
    assert (entry["format"], entry["template"]) == ("js-module", "src/lang/en.js")
    assert crowdin.files(js)[0] == []
    # Qt's, or not read from a repository: as before.
    for xml in ({"src/lang/en.ts": "ts"}, None):
        [entry] = crowdin.files(config, xml=xml)[0]
        assert entry["format"] == "ts"


def test_gettext_sources():
    config = """files:
  - source: /texts/en_US.po
    translation: /texts/%locale_with_underscore%.po
  - source: /po/app.pot
    translation: /po/%two_letters_code%.po
  - source: /lang/en.po
    type: gettext
    translation: /lang/%two_letters_code%.po
  - source: /res/en.po
    type: json
    translation: /res/%two_letters_code%.po
"""
    assert crowdin.gettext_sources(config) == ["texts/en_US.po", "lang/en.po"]


@pytest.mark.parametrize("given", [None, "gettext"])
def test_files_keyed_po(given):
    """A .po source keyed by id, read so from the repository, is po-mono:
    its English is the template (#3889)."""
    config = "files: [{source: /texts/en_US.po, %stranslation: '/texts/%%locale%%.po'}]" % (
        "type: %s, " % given if given else "")
    [entry] = crowdin.files(config, xml={"texts/en_US.po": "po-mono"})[0]
    assert (entry["format"], entry["template"], entry["source"]) == (
        "po-mono", "texts/en_US.po", None)
    [entry] = crowdin.files(config)[0]
    assert (entry["format"], entry["template"]) == ("po", None)


@pytest.mark.parametrize("text, expected", [
    ('msgid ""\nmsgstr ""\n' + "".join('\nmsgid "app.key%d"\nmsgstr "Text %d"\n' % (n, n)
                                       for n in range(6)), "po-mono"),
    ('msgid ""\nmsgstr ""\n' + "".join('\nmsgid "Open %d"\nmsgstr ""\n' % n
                                       for n in range(6)), None),
    ('msgid "unclosed\n', None),
])
def test_po_format(tmp_path, monkeypatch, text, expected):
    monkeypatch.setattr(repositories, "read_file", lambda directory, path: text)
    assert repositories.po_format(str(tmp_path), "texts/en_US.po", ["texts/en_US.po"]) == expected
    assert repositories.po_format(str(tmp_path), "texts/en_US.po", ["README"]) is None


def test_xml_format_not_text(tmp_path, monkeypatch):
    def undecodable(directory, path):
        return b"\xff".decode("utf-8")
    monkeypatch.setattr(repositories, "read_file", undecodable)
    assert crowdin.xml_format(str(tmp_path), "src/*.xml", ["src/a.xml"]) is None


def test_repository_typeless_xml(tmp_path):
    repo = tmp_path / "repo"
    resources = '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n' \
                '<string name="save">%s</string>\n</resources>\n'
    files = {"crowdin.yml": XML_CONFIG,
             "app/localization/source/strings_main.xml": resources % "Save",
             "app/localization/translations/af/strings_main.xml": resources % "Stoor",
             "app/layout/main.xml": "<LinearLayout/>\n",
             "app/layout-af/main.xml": "<LinearLayout/>\n"}
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    subprocess.run(["sh", "-c", "git init -q -b main && git add . && git -c user.name=t "
                    "-c user.email=t@example.org commit -q -m crowdin"], cwd=repo, check=True)
    url = repo.as_uri()
    assert crowdin.repository(url)[2] == {"app/localization/source/*.xml": "android",
                                          "app/layout/*.xml": None}
    found, skipped = crowdin.blocks([url], "crowdin", pause=0)
    assert [(b["files"], b.get("format"), b.get("template")) for b in found] == [
        (["app/localization/translations/{lang}/*.xml"], "android",
         "app/localization/source/*.xml")]
    assert skipped == {("files", "type .xml"): 1}


def test_crowdin_own_codes():
    """Crowdin's two_letters_code gives Brazilian Portuguese as pb; a
    project's own mapping wins."""
    config = "files: [{source: /po/en.po, translation: '/po/%two_letters_code%.po'}]"
    mapped = config[:-2] + ", languages_mapping: {two_letters_code: {pt-PT: pb}}}]"
    trees = {"https://github.com/org/%s" % name: (["po/en.po", "po/pb.po", "po/pt.po"],
                                                 {"crowdin.yml": text})
             for name, text in (("own", config), ("mapped", mapped))}
    found, _ = generated(["https://github.com/org/own", "https://github.com/org/mapped"],
                         trees=trees)
    assert [block.get("languages") for block in found] == [{"pb": "pt_BR"}, {"pb": "pt_PT"}]


def test_crowdin_mapped_names():
    """A languages_mapping naming folders by language name gives a block
    whose mask finds them through its languages table (#4225)."""
    config = ("files: [{source: /po/en/app.po, translation: '/po/%two_letters_code%/app.po', "
              "languages_mapping: {two_letters_code: {zh-CN: chinese, pt-BR: portuguese_brazil}}}]")
    url = "https://github.com/org/names"
    trees = {url: (["po/en/app.po", "po/chinese/app.po", "po/portuguese_brazil/app.po"],
                   {"crowdin.yml": config})}
    found, _ = generated([url], trees=trees)
    assert [(block["files"], block.get("languages")) for block in found] == [
        (["po/{lang}/app.po"], {"chinese": "zh_CN", "portuguese_brazil": "pt_BR"})]


def test_files_name_from_wildcard_stem():
    """A file pattern's name is its stem without wildcards or the dot they leave."""
    config = ("files: [{source: /res/values/*.strings.xml, "
              "translation: '/res/values-%android_code%/%original_file_name%'}]")
    [entry] = crowdin.files(config)[0]
    assert entry["name"] == "strings"


def test_blocks_new_block_keeps_off_previous_name():
    """A new block read before one generated before doesn't take its name
    (pob-redux's new plugin took -3 from the next one, which became -4,
    #4199)."""
    previous = {identity("https://github.com/org/app", None, "web/locale/en/*.json", False, None):
                "crowdin-app"}
    found, _ = generated(["https://github.com/org/app"], names=Names(previous=previous))
    assert [(b["name"], b["files"]) for b in found] == [
        ("crowdin-app-2", ["po/{lang}.po"]),
        ("crowdin-app-strings", ["res/values-{lang}/strings.xml"]),
        ("crowdin-app", ["web/locale/{lang}/*.json"])]


def test_blocks_invalid_kept_block_takes_no_name():
    """A block generated before that isn't valid now doesn't hold its name
    from a new sibling (#4199)."""
    url = "https://git.example/o/app"
    previous = {(identity(url, None, None, False, None), ("x/{lang}.po",)): "t-app"}

    def resolve(url):
        return [{"suffix": None, "files": ["po/{lang}.po"]},
                {"suffix": "x", "files": ["x/{lang}.po"], "format": "no-such-format"}], {}
    found, skipped = repositories.blocks([url], "t", resolve, "files", pause=0,
                                         names=Names(previous=previous))
    assert [b["name"] for b in found] == ["t-app"]
    assert list(skipped) == [("files", next(iter(skipped))[1])]
    assert "not a valid block" in next(iter(skipped))[1]


QT_TS = ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE TS>\n<TS version="2.1" language="de">\n'
         '<context><name>Main</name><message><source>Save</source>'
         '<translation>Speichern</translation></message></context>\n</TS>\n')
TYPESCRIPT = "export default {\n  save: 'Speichern',\n};\n"


@pytest.mark.parametrize("translation, other, expected", [
    (QT_TS, TYPESCRIPT, "ts"),
    (TYPESCRIPT, QT_TS, None),
])
def test_repository_ts_without_source(tmp_path, translation, other, expected):
    """A typeless .ts source missing from the repository is judged by the
    first translation its pattern matches with a language code, not by
    another .ts file before it (#4158). A TypeScript module isn't read
    without its English (#3845)."""
    repo = tmp_path / "repo"
    config = ("files: [{source: /app/translations/App_.ts, "
              "translation: '/app/translations/App_%two_letters_code%.ts'}]\n")
    files = {"crowdin.yml": config, "app/main.ts": other,
             "app/translations/App_backup.ts": other,
             "app/translations/App_de.ts": translation}
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    subprocess.run(["sh", "-c", "git init -q -b main && git add . && git -c user.name=t "
                    "-c user.email=t@example.org commit -q -m crowdin"], cwd=repo, check=True)
    url = repo.as_uri()
    assert crowdin.repository(url)[2] == {"app/translations/App_.ts": expected}
    found, skipped = crowdin.blocks([url], "crowdin", pause=0)
    if expected:
        assert [(b["files"], b.get("format")) for b in found] == [
            (["app/translations/App_{lang}.ts"], "ts")]
    else:
        assert (found, skipped) == ([], {("files", "type .ts"): 1})
