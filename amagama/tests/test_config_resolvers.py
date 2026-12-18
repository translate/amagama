#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import json
import subprocess

from amagama.updater import inlang, l10ntoml, lingui, localazy
from amagama.updater.generate import Names, check_block

URL = "https://git.example/org/app"


def generated(module, paths, texts, prefix="t"):
    """module.blocks() of one repository with paths and its configurations' texts."""
    found, skipped = module.blocks([URL], prefix, names=Names(), pause=0,
                                   read=lambda url: (paths, texts))
    for block in found:
        check_block(block)
    return {block["name"]: block for block in found}, skipped


L10N = """
basepath = "."
[env]
    l = "{l10n_base}/locales/{locale}/"
[[paths]]
    reference = "locales/en/**"
    l10n = "{l}**"
[[paths]]
    reference = "app/res/values/strings.xml"
    l10n = "app/res/values-{android_locale}/strings.xml"
[[paths]]
    reference = "other/en/*.ftl"
    l10n = "{l10n_base}/../l10n/{locale}/*.ftl"
[[paths]]
    reference = "x.ini"
    l10n = "x-{locale}.ini"
[[paths]]
    l10n = "nothing"
"""


def test_l10n_toml():
    paths = ["l10n.toml", "locales/en/main.ftl", "locales/en/sub/a.ftl", "locales/en/b.properties",
             "locales/de/main.ftl", "locales/de/b.properties", "app/res/values/strings.xml",
             "app/res/values-de/strings.xml", "x.ini", "x-de.ini"]
    found, skipped = generated(l10ntoml, paths, {"l10n.toml": L10N})
    assert {name: (b["files"], b.get("format"), b.get("template")) for name, b in found.items()} \
        == {"t-app-locales": (["locales/{lang}/**/*.ftl"], "fluent", "locales/en/**/*.ftl"),
            "t-app-locales-2": (["locales/{lang}/**/*.properties"], "properties",
                                "locales/en/**/*.properties"),
            "t-app-strings": (["app/res/values-{lang}/strings.xml"], "android",
                              "app/res/values/strings.xml")}
    assert skipped == {("paths", "path outside the repository"): 1, ("paths", "type .ini"): 1,
                       ("paths", "path without reference or l10n"): 1}


def test_l10n_toml_basepath_and_errors():
    paths = ["sub/l10n.toml", "sub/en-US/a.ftl", "sub/fr/a.ftl"]
    text = 'basepath = "."\n[[paths]]\nreference = "en-US/*.ftl"\nl10n = "{locale}/*.ftl"\n'
    found, skipped = generated(l10ntoml, paths, {"sub/l10n.toml": text, "l10n.toml": "[[x"})
    assert [b["files"] for b in found.values()] == [["sub/{lang}/*.ftl"]]
    assert skipped == {("paths", "unreadable l10n.toml"): 1}
    found, skipped = generated(l10ntoml, paths, {})
    assert skipped == {("repositories", "no l10n.toml"): 1}
    text = '[[paths]]\nreference = "en.ftl"\nl10n = "translated.ftl"\n'
    found, skipped = generated(l10ntoml, paths, {"l10n.toml": text, "x/l10n.toml": None})
    assert skipped == {("paths", "l10n without {locale}"): 1,
                       ("paths", "unreadable l10n.toml"): 1}


LINGUI = """
import { defineConfig } from '@lingui/conf';
import { formatter } from '@lingui/format-po';
export default defineConfig({
  sourceLocale: 'en',
  locales: ['en', 'de'],
  catalogs: [{ path: '<rootDir>/src/locales/{locale}/messages', include: ['src'] }],
  format: formatter({ lineNumbers: false }),
});
"""


def test_lingui():
    paths = ["web/lingui.config.ts", "web/src/locales/en/messages.po",
             "web/src/locales/de/messages.po"]
    found, skipped = generated(lingui, paths, {"web/lingui.config.ts": LINGUI})
    assert found == {"t-app": {"name": "t-app", "title": "app", "source": "git", "url": URL,
                               "files": ["web/src/locales/{lang}/messages.po"],
                               "exclude": ["web/src/locales/en/messages.po"],
                               "sparse": ["web/src/locales/*/messages.po"]}}
    assert skipped == {}


def test_lingui_keyed():
    """An English PO catalog keyed by id (explicit message ids) is the
    template of PO read by id (#3889)."""
    paths = ["web/lingui.config.ts", "web/src/locales/en/messages.po",
             "web/src/locales/de/messages.po"]
    found, _ = lingui.blocks([URL], "t", names=Names(), pause=0, read=lambda url: (
        paths, {"web/lingui.config.ts": LINGUI}, {"web/src/locales/en/messages.po"}))
    [block] = found
    check_block(block)
    assert (block["files"], block["format"], block["template"]) == (
        ["web/src/locales/{lang}/messages.po"], "po-mono", "web/src/locales/en/messages.po")


def test_lingui_keyed_from_repository(tmp_path):
    repo = tmp_path / "repo"
    po = 'msgid ""\nmsgstr ""\n' + "".join('\nmsgid "app.key%d"\nmsgstr "%s %d"\n' % (n, "%s", n)
                                           for n in range(6))
    files = {"lingui.config.js": "export default { catalogs: [{ path: 'locales/{locale}' }] }",
             "locales/en.po": po % (("Text",) * 6), "locales/de.po": po % (("Text",) * 6)}
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    subprocess.run(["sh", "-c", "git init -q -b main && git add . && git -c user.name=t "
                    "-c user.email=t@example.org commit -q -m c"], cwd=repo, check=True)
    assert lingui.repository(repo.as_uri())[2] == {"locales/en.po"}
    [block] = lingui.blocks([repo.as_uri()], "t", names=Names(), pause=0)[0]
    assert (block["format"], block["template"]) == ("po-mono", "locales/en.po")


def test_lingui_json_and_package_json():
    paths = ["package.json", "locale/en.json", "locale/de.json"]
    config = {"name": "app", "lingui": {"catalogs": [{"path": "locale/{locale}"}],
                                        "format": "minimal", "sourceLocale": "en"}}
    found, skipped = generated(lingui, paths, {"package.json": json.dumps(config)})
    [block] = found.values()
    assert (block["files"], block["format"], block["template"]) == (
        ["locale/{lang}.json"], "json", "locale/en.json")
    config = {"catalogs": [{"path": "locale/{locale}"}], "format": "minimal"}
    found, _ = generated(lingui, paths, {".linguirc": json.dumps(config)})
    assert len(found) == 1


def test_lingui_left_out():
    paths = ["lingui.config.js"]
    cases = [
        ("export default { catalogs: [{ path: catalogPath }] }",
         "no catalog path with {locale} the patterns can read"),
        ("export default { format: 'csv', catalogs: [{ path: 'l/{locale}' }] }", "format csv"),
        ("export default { sourceLocale: 'de', catalogs: [{ path: 'l/{locale}' }] }",
         "source not English"),
        ("export default { catalogs: [{ path: '../{locale}' }] }",
         "catalog outside the repository"),
    ]
    for text, reason in cases:
        assert generated(lingui, paths, {"lingui.config.js": text})[1] == {("catalogs", reason): 1}
    assert generated(lingui, paths, {"package.json": '{"name": "x"}'})[1] == {
        ("repositories", "no Lingui configuration"): 1}
    assert generated(lingui, paths, {"package.json": "{"})[1] == {
        ("repositories", "no Lingui configuration"): 1}
    assert generated(lingui, paths, {"lingui.config.js": None})[1] == {
        ("catalogs", "unreadable configuration"): 1}
    assert lingui.settings(".linguirc", "[]") is None


def test_inlang():
    settings = {
        "sourceLanguageTag": "en",
        "languageTags": ["en", "de"],
        "plugin.inlang.i18next": {"pathPattern": {"common": "./locales/{languageTag}/common.json",
                                                  "extra": "./locales/{languageTag}/x.yaml"}},
        "plugin.inlang.messageFormat": {"pathPattern": "./messages/{languageTag}.json"},
        "plugin.inlang.other": {"pathPattern": "./nothing.json"},
    }
    paths = ["web/project.inlang/settings.json", "web/locales/en/common.json",
             "web/locales/de/common.json", "web/messages/en.json", "web/messages/de.json"]
    found, skipped = generated(inlang, paths,
                               {"web/project.inlang/settings.json": json.dumps(settings)})
    assert {name: (b["files"], b["template"]) for name, b in found.items()} == {
        "t-app-locales": (["web/locales/{lang}/common.json"], "web/locales/en/common.json"),
        "t-app-messages": (["web/messages/{lang}.json"], "web/messages/en.json")}
    assert skipped == {("patterns", "pathPattern without a language or not JSON"): 2}


def test_inlang_left_out():
    path = "project.inlang/settings.json"
    cases = [
        ("{", "unreadable settings.json"),
        (json.dumps({"baseLocale": "de"}), "source not English"),
        (json.dumps({"baseLocale": "en"}), "no plugin with a pathPattern"),
    ]
    for text, reason in cases:
        assert generated(inlang, [path], {path: text})[1] == {("patterns", reason): 1}
    assert generated(inlang, [path], {path: None})[1] == {
        ("patterns", "unreadable settings.json"): 1}
    assert generated(inlang, [], {})[1] == {
        ("repositories", "no project.inlang/settings.json"): 1}
    text = json.dumps({"baseLocale": "en", "plugin.x": {"pathPattern": "m/{locale}.json"}})
    assert generated(inlang, [path], {path: text})[1] == {
        ("patterns", "pathPattern matches nothing"): 1}


def test_read_from_repository(tmp_path):
    repo = tmp_path / "repo"
    files = {
        "l10n.toml": '[[paths]]\nreference = "ftl/en/a.ftl"\nl10n = "ftl/{locale}/a.ftl"\n',
        "ftl/en/a.ftl": "a = A\n", "ftl/de/a.ftl": "a = Ä\n",
        "lingui.config.js": "export default { format: '@lingui/format-json', "
                            "catalogs: [{ path: 'js/{locale}' }] }",
        "js/en.json": '{"a": "A"}', "js/de.json": '{"a": "Ä"}',
        "project.inlang/settings.json": json.dumps(
            {"baseLocale": "en", "plugin.inlang.messageFormat": {"pathPattern": "m/{locale}.json"}}),
        "m/en.json": '{"a": "A"}', "m/de.json": '{"a": "Ä"}',
    }
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    subprocess.run(["sh", "-c", "git init -q -b main && git add . && git -c user.name=t "
                    "-c user.email=t@example.org commit -q -m c"], cwd=repo, check=True)
    gone = (tmp_path / "gone").as_uri()
    for module, mask in ((l10ntoml, "ftl/{lang}/a.ftl"), (lingui, "js/{lang}.json"),
                         (inlang, "m/{lang}.json")):
        found, skipped = module.blocks([repo.as_uri(), gone], "t", names=Names(), pause=0)
        assert [block["files"] for block in found] == [[mask]]
        assert skipped == {("repositories", "not found"): 1}


def test_localazy_element():
    """Element web's: remote files picked by conditions, the language as
    ${langLsrUnderscore}, a wildcard upload of the translations (#4120)."""
    config = {
        "upload": {"type": "json", "files": [
            {"pattern": "apps/web/src/i18n/strings/en_EN.json", "file": "element-web.json",
             "lang": "inherited"},
            {"group": "existing", "pattern": "apps/web/src/i18n/strings/*.json",
             "file": "element-web.json", "lang": "${autodetectLang}",
             "excludes": ["apps/web/src/i18n/strings/en_EN.json"]},
            {"pattern": "apps/desktop/src/i18n/strings/en_EN.json", "file": "element-desktop.json",
             "lang": "inherited"}]},
        "download": {"files": [
            {"conditions": "equals: ${file}, element-web.json",
             "output": "apps/web/src/i18n/strings/${langLsrUnderscore}.json"},
            {"conditions": ["equals: ${file}, element-desktop.json"],
             "output": "apps/desktop/src/i18n/strings/${langLsrUnderscore}.json"}]}}
    paths = ["localazy.json", "apps/web/src/i18n/strings/en_EN.json",
             "apps/web/src/i18n/strings/de_DE.json", "apps/web/src/i18n/strings/zh_Hans.json",
             "apps/desktop/src/i18n/strings/en_EN.json", "apps/desktop/src/i18n/strings/af.json"]
    found, skipped = generated(localazy, paths, {"localazy.json": json.dumps(config)})
    assert {name: (b["files"], b["template"], b["format"]) for name, b in found.items()} == {
        "t-app-element-desktop": (["apps/desktop/src/i18n/strings/{lang}.json"],
                                  "apps/desktop/src/i18n/strings/en_EN.json", "json"),
        "t-app-element-web": (["apps/web/src/i18n/strings/{lang}.json"],
                              "apps/web/src/i18n/strings/en_EN.json", "json")}
    assert skipped == {}


def test_localazy_variants():
    """Element Call's ${file}, BambuStudio's languages listed one by one
    under a download folder, Indiekit's own ${module}, quickbox's one
    output, and a configuration with no download section."""
    cases = [
        ({"upload": {"type": "json", "files": [{"pattern": "locales/en/app.json",
                                                "lang": "inherited"}]},
          "download": {"files": [{"conditions": ["equals: ${file}, app.json"],
                                  "output": "locales/${langLsrDash}/${file}"}]}},
         ["locales/en/app.json", "locales/pt-BR/app.json"],
         {"t-app-app": (["locales/{lang}/app.json"], "locales/en/app.json")}),
        ({"upload": {"files": [{"type": "po", "pattern": "bbl/i18n/en/Bambu_en.po", "lang": "en"},
                               {"type": "po", "pattern": "bbl/i18n/fr/Bambu_fr.po", "lang": "fr"}]},
          "download": {"folder": "bbl/i18n", "files": {"output": "${lang}/Bambu_${lang}.po"}}},
         ["bbl/i18n/en/Bambu_en.po", "bbl/i18n/fr/Bambu_fr.po"],
         {"t-app": (["bbl/i18n/{lang}/Bambu_*.po"], None)}),
        ({"upload": {"type": "json", "files": [
            {"file": "en.json", "pattern": "packages/endpoint-auth/locales/en.json",
             "module": "endpoint-auth"},
            {"file": "en.json", "pattern": "packages/endpoint-files/locales/en.json",
             "module": "endpoint-files"}]},
          "download": {"files": "packages/${module}/locales/${lang}.json"}},
         ["packages/endpoint-auth/locales/en.json", "packages/endpoint-auth/locales/sr.json",
          "packages/endpoint-files/locales/en.json", "packages/endpoint-files/locales/sr.json"],
         {"t-app-endpoint-auth": (["packages/endpoint-auth/locales/{lang}.json"],
                                  "packages/endpoint-auth/locales/en.json"),
          "t-app-endpoint-files": (["packages/endpoint-files/locales/{lang}.json"],
                                   "packages/endpoint-files/locales/en.json")}),
        ({"upload": {"type": "json", "files": [
            {"pattern": "lang/lang_en.json", "lang": "en", "file": "lang.json"}]},
          "download": {"files": "lang/lang_${lang}.json"}},
         ["lang/lang_en.json", "lang/lang_zu.json"],
         {"t-app-lang": (["lang/lang_{lang}.json"], "lang/lang_en.json")}),
        ({"upload": {"type": "json", "files": [
            {"pattern": "locales/en/app.json", "lang": "inherited"},
            {"pattern": "locales/*/app.json", "lang": "${autodetectLang}",
             "excludes": ["locales/en/app.json", "locales/qps/app.json"]}]}},
         ["locales/en/app.json", "locales/xh/app.json", "locales/qps/app.json"],
         {"t-app-app": (["locales/{lang}/app.json"], "locales/en/app.json")}),
        # unsaged's: a download section only.
        ({"download": {"files": "messages/${lang}.json"}},
         ["messages/en.json", "messages/nso.json"],
         {"t-app-messages": (["messages/{lang}.json"], "messages/en.json")}),
        # Patterns under upload.folder.
        ({"upload": {"type": "json", "folder": "src", "files": [{"pattern": "en.json"}]},
          "download": {"folder": "src", "files": "${lang}.json"}},
         ["src/en.json", "src/tn.json"],
         {"t-app-messages": (["src/{lang}.json"], "src/en.json")}),
    ]
    for config, paths, expected in cases:
        found, skipped = generated(localazy, ["localazy.json"] + paths,
                                   {"localazy.json": json.dumps(config)})
        assert {name: (b["files"], b.get("template")) for name, b in found.items()} == expected
        assert skipped == {}
        if any(path.startswith("locales/qps") for path in paths):
            # Left out by excludes, as Localazy leaves it.
            assert found["t-app-app"]["exclude"] == ["locales/qps/app.json"]


def test_localazy_left_out():
    path = "localazy.json"
    source = {"pattern": "l/en.json", "lang": "inherited"}
    cases = [
        ("{", "unreadable localazy.json"),
        ("[]", "unreadable localazy.json"),
        ({"version": "1.0", "url": "https://x.example/app.zip"}, "not a Localazy configuration"),
        ({"upload": {"type": ["json"], "files": [source]}},
         "upload entry with a type or language that isn't text"),
        ({"upload": {"type": "json", "files": [dict(source, lang={"en": 1})]}},
         "upload entry with a type or language that isn't text"),
        ({"download": {"files": [{"conditions": "equals: ${file}, a.json",
                                  "output": "l/${lang}.json"}]}},
         "output with conditions, without an upload section"),
        ({"upload": {"type": "yaml", "files": [source]}}, "type amaGama doesn't read"),
        ({"upload": {"type": "json", "files": [dict(source, pattern="../x/en.json")]}},
         "pattern outside the repository"),
        ({"upload": {"type": "json", "files": [{"pattern": "l/de.json", "lang": "de"}]},
          "download": {"files": "l/${lang}.json"}}, "no English source file"),
        ({"upload": {"type": "json", "files": [source]},
          "download": {"files": [{"conditions": "contains: ${file}, en", "output": "l/${lang}.json"}]}},
         "condition amaGama doesn't read"),
        ({"upload": {"type": "json", "files": [source]},
          "download": {"files": "l/${lang}/${other}.json"}},
         "output without a language, or with a variable not set"),
        ({"upload": {"type": "json", "files": [source]}}, "no download output"),
        ({"upload": {"type": "json", "files": [source]}, "download": {"files": "l/${lang}.json"}},
         "output matches nothing"),
    ]
    for config, reason in cases:
        text = config if isinstance(config, str) else json.dumps(config)
        assert generated(localazy, [path, "l/en.json"], {path: text})[1] == {
            ("patterns", reason): 1}, reason
    assert generated(localazy, [], {})[1] == {("repositories", "no localazy.json"): 1}
