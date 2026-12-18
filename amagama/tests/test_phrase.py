#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Blocks from Phrase configurations (#4120)."""

from amagama.tests.test_config_resolvers import generated
from amagama.updater import phrase

OTWARCHIVE = """\
phrase:
  project_id: x
  file_format: yml
  push:
    sources:
      - file: ./config/locales/controllers/en.yml
        params:
          update_translations: true
      - file: ./config/locales/views/en.yml
"""

STRIPE = """\
phraseapp:
  project_id: x
  file_format: strings
  pull:
    targets:
    - file: stripe/res/values-<locale_code>/strings.xml
      params:
        file_format: xml
"""

TENTEN = """\
phrase:
  push:
    sources:
    - file: ./_locales/<locale_name>/messages.json
      params:
        file_format: json
  pull:
    targets:
    - file: ./_locales/<locale_name>/messages.json
      params:
        file_format: json
"""


def blocks_of(text, paths, config=".phrase.yml"):
    found, skipped = generated(phrase, [config] + paths, {config: text})
    return {name: (b["files"], b.get("template"), b.get("format")) for name, b in found.items()}, \
        skipped


def test_push_only():
    """The Archive of Our Own's: English files pushed, the languages beside
    them, named by their directory."""
    found, skipped = blocks_of(OTWARCHIVE, [
        "config/locales/controllers/en.yml", "config/locales/controllers/fr.yml",
        "config/locales/views/en.yml", "config/locales/views/zu.yml"])
    assert found == {
        "t-app-controllers": (["config/locales/controllers/{lang}.yml"],
                              "config/locales/controllers/en.yml", "ruby-yaml"),
        "t-app-views": (["config/locales/views/{lang}.yml"], "config/locales/views/en.yml",
                        "ruby-yaml")}
    assert skipped == {}


def test_targets_per_language():
    """The Archive of Our Own's: a target per language, its code in the
    path; the English in several files pushed, each a block pairing its
    keys with the exports."""
    text = OTWARCHIVE + """\
  pull:
    targets:
      - file: ./config/locales/phrase-exports/af.yml
        params:
          locale_id: af
      - file: ./config/locales/phrase-exports/zu.yml
        params:
          locale_id: zu
      - file: ./config/locales/phrase-exports/x.yml
        params:
          locale_id: 0f3a9c
"""
    found, skipped = blocks_of(text, [
        "config/locales/controllers/en.yml", "config/locales/views/en.yml",
        "config/locales/phrase-exports/af.yml", "config/locales/phrase-exports/zu.yml"])
    assert found == {
        "t-app-controllers": (["config/locales/phrase-exports/{lang}.yml"],
                              "config/locales/controllers/en.yml", "ruby-yaml"),
        "t-app-views": (["config/locales/phrase-exports/{lang}.yml"],
                        "config/locales/views/en.yml", "ruby-yaml")}
    # A locale given by Phrase's id, not in the path.
    assert skipped == {("patterns", "target for one language"): 1}


def test_pull_targets():
    """Stripe's .phraseapp.yml: an Android target with <locale_code>, its
    English the default values; 10ten's WebExtension messages."""
    found, skipped = blocks_of(STRIPE, ["stripe/res/values/strings.xml",
                                        "stripe/res/values-af/strings.xml"], ".phraseapp.yml")
    assert found == {"t-app-strings": (["stripe/res/values-{lang}/strings.xml"],
                                       "stripe/res/values/strings.xml", "android")}
    found, skipped = blocks_of(TENTEN, ["_locales/en/messages.json", "_locales/xh/messages.json"])
    assert found == {"t-app-messages": (["_locales/{lang}/messages.json"],
                                        "_locales/en/messages.json", "webextension")}
    assert skipped == {}


def test_gettext_source():
    """A bilingual format's English file is its source, not a template."""
    text = ("phrase:\n  file_format: gettext\n  push:\n    sources:\n"
            "    - file: po/en.po\n  pull:\n    targets:\n    - file: po/<locale_code>.po\n")
    found, skipped = generated(phrase, [".phrase.yml", "po/en.po", "po/tn.po"],
                               {".phrase.yml": text})
    [block] = found.values()
    assert (block["files"], block.get("template"), block.get("exclude")) == (
        ["po/{lang}.po"], None, ["po/en.po"])


def test_left_out():
    config = ".phrase.yml"
    cases = [
        ("{", "unreadable Phrase configuration"),
        ("- a list\n", "unreadable Phrase configuration"),
        ("other:\n  key: value\n", "not a Phrase configuration"),
        # MineColonies': every language pushed at once, one pulled.
        ("phraseapp:\n  file_format: properties\n  push:\n    sources:\n"
         "    - file: lang/*.lang\n  pull:\n    targets:\n    - file: lang/en_UK.lang\n",
         None),
        ("phrase:\n  file_format: yml\n  push:\n    sources:\n    - file: a/de.yml\n"
         "      params:\n        locale_id: de\n", "source not English"),
        ("phrase:\n  file_format: madeup\n  pull:\n    targets:\n    - file: a/<locale_code>.x\n",
         "format amaGama doesn't read"),
        ("phrase:\n  file_format: yml\n  push:\n    sources:\n    - file: ../x/en.yml\n",
         "file outside the repository"),
        ("phrase:\n  file_format: yml\n  push:\n    sources:\n    - file: a/strings.yml\n",
         "English file without a language code in its path"),
        ("phrase:\n  project_id: x\n", "no files"),
    ]
    for text, reason in cases:
        skipped = generated(phrase, [config], {config: text})[1]
        if reason is None:
            assert skipped == {("patterns", "source pattern with a wildcard"): 1,
                               ("patterns", "target for one language"): 1}
        else:
            assert skipped == {("patterns", reason): 1}, (text, skipped)
    assert generated(phrase, [], {})[1] == {("repositories", "no Phrase configuration"): 1}
    # A mask matching nothing in the repository.
    assert generated(phrase, [config], {config: OTWARCHIVE})[1] == {
        ("patterns", "file matches nothing"): 2}
