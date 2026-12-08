#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import pytest

from amagama.tests import test_pairing
from amagama.updater import languages
from amagama.tests.test_updater import block
from amagama.updater.languages import (MACROLANGUAGES, described, is_android_locale,
                                       map_language, normalise_language, not_language)
from amagama.updater.sources import load_sources


@pytest.mark.parametrize("code, expected", [
    ("af", "af"),
    ("af-ZA", "af_ZA"),
    ("pt_BR", "pt_BR"),
    ("pt-BR", "pt_BR"),
    ("pt_br", "pt_BR"),
    ("es-419", "es_419"),
    # Android resource qualifiers.
    ("pt-rBR", "pt_BR"),
    ("b+sr+Latn", "sr@latin"),
    ("b+es+419", "es_419"),
    # Scripts: a second script becomes a modifier, the usual one is dropped.
    ("sr-Latn", "sr@latin"),
    ("sr_Latn", "sr@latin"),
    ("sr-Latn-RS", "sr_RS@latin"),
    ("sr-Cyrl", "sr"),
    ("kmr-Latn", "ku"),
    ("skr-arab", "skr"),
    # A script that isn't the usual one stays, so two scripts don't merge;
    # the usual one, CLDR's likely script, is left out (#3928).
    ("aeb-arab", "aeb"),
    ("aeb-latn", "aeb@latin"),
    ("cdo-hant", "cdo@hant"),
    ("sat-Olck", "sat"),
    ("sat-Deva", "sat@devanagari"),
    ("ks-Deva", "ks@devanagari"),
    ("mni-Beng", "mni"),
    ("mni-Mtei", "mni@mtei"),
    ("got-Goth", "got"),
    ("vai-Vaii", "vai"),  # codespell:ignore vai
    # ...but where projects write the language in another: Crimean Tatar.
    ("crh@latin", "crh"),
    ("crh-Cyrl", "crh@cyrillic"),
    # A script by any name.
    ("mni@bengali", "mni"),
    ("mni@beng", "mni"),  # codespell:ignore beng
    ("sat@olchiki", "sat"),
    ("kok@roman", "kok@latin"),
    ("ady@cyrillic", "ady"),
    ("kbd@cyrillic", "kbd"),
    ("su@latin", "su"),
    # ...and Simplified and Traditional, words a variant could be, aren't.
    ("sr@traditional", "sr@traditional"),
    # Chinese's script is its region's, as zh-Hans is zh_CN.
    ("zh@hans", "zh_CN"),
    ("zh@hant", "zh_TW"),
    ("zh_HK@hant", "zh_HK"),
    # A variant's other spellings.
    ("sr@ije", "sr@ijekavian"),
    ("sr@ijekavian", "sr@ijekavian"),
    ("sr@ijekavianlatin", "sr@ijekavianlatin"),
    # ...that language's alone.
    ("en@ije", "en@ije"),
    ("sr@latin", "sr@latin"),
    ("sr@Latn", "sr@latin"),
    ("zh_Hans_CN", "zh_CN"),
    ("zh-Hans-SG", "zh_SG"),
    ("sr_RS@latin", "sr_RS@latin"),
    ("uz-Cyrl", "uz@cyrillic"),
    ("uz@cyrillic", "uz@cyrillic"),
    ("uz@latin", "uz"),
    ("uz@Latn", "uz"),
    ("sr@cyrillic", "sr"),
    ("sr_RS@cyrillic", "sr_RS"),
    ("kmr@latin", "ku"),
    ("yue@hant", "yue"),
    # Extended language subtags and grandfathered tags: the language they name.
    ("zh-yue", "yue"),
    ("zh-yue-HK", "yue_HK"),
    ("zh-hak", "hak"),
    ("ar-arz", "arz"),
    ("ms-zsm", "zsm"),
    ("sgn-ase", "ase"),
    ("zh-min-nan", "nan"),
    # Mandarin is what Chinese software is translated into: it stays zh.
    ("zh-cmn", "zh"),
    ("zh-guoyu", "zh"),
    ("zh-cmn-Hans-CN", "zh_CN"),
    ("zh-cmn-Hant", "zh_TW"),
    # An extended subtag is a language of ISO 639-3, not a collective code.
    ("zh-afa", "zh"),
    ("zh-hakka", "hak"),
    ("art-lojban", "jbo"),
    ("no-bok", "nb"),
    ("i-klingon", "tlh"),
    ("zh-und", "zh"),
    ("zh-mac", "zh"),
    # A POSIX codeset is left out.
    ("de_DE.UTF-8", "de_DE"),
    ("pt_BR.UTF-8", "pt_BR"),
    ("de_DE.utf8", "de_DE"),
    ("de.UTF-8", "de"),
    ("sr_RS.UTF-8@latin", "sr_RS@latin"),
    ("de_DE.ISO-8859-1", "de_DE"),
    # Only a charset's name is a codeset: a backup's suffix isn't.
    ("fr.bak", None),
    ("de.orig", None),
    ("B+sr+Latn", "sr@latin"),
    # Chinese scripts stand for their usual region.
    ("zh-Hans", "zh_CN"),
    ("zh_Hans", "zh_CN"),
    ("zh-Hant", "zh_TW"),
    ("zh-Hant-HK", "zh_HK"),
    ("zh_CN", "zh_CN"),
    # Variants.
    ("ca@valencia", "ca@valencia"),
    ("ca-valencia", "ca@valencia"),
    ("ca-ES-valencia", "ca_ES@valencia"),
    ("be@tarask", "be@tarask"),
    ("ja-JP-mac", "ja_JP"),
    # Replaced codes.
    ("iw", "he"),
    ("in", "id"),
    ("iw_IL", "he_IL"),
    ("bh", "bih"),
    ("bh-rIN", "bih_IN"),
    # Crowdin's codes for languages without an ISO 639-1 code (#3947).
    ("me-ME", "cnr_ME"),
    ("me_ME", "cnr_ME"),
    ("ry_ua", "rue_UA"),
    ("ry-UA", "rue_UA"),
    ("ns-ZA", "nso_ZA"),
    # A country's code for its language.
    ("cn", "zh_CN"),
    ("ua", "uk"),
    ("GR", "el"),
    ("jp", "ja"),
    ("np", "ne"),
    ("vn", "vi"),
    ("dk", "da"),
    # Serbia's code doesn't say which script: a block says.
    ("rs", None),
    ("gr_GR", "el_GR"),
    ("jp_JP", "ja_JP"),
    ("cn_CN", "zh_CN"),
    ("cn_TW", "zh_TW"),
    # Not a country's code alone: a language with a region.
    ("uk_UA", "uk_UA"),
    ("ast", "ast"),
    ("fil", "fil"),
    # Not languages.
    ("night", None),
    ("x!", None),
    ("pt-!!", None),
    ("", None),
    ("po", None),
    ("fu", None),
    ("xx", None),
    ("qpv", None),
    # Collective codes are kept; retired ones aren't languages.
    ("ber", "ber"),
    ("son", "son"),
    ("nah", "nah"),
    ("eml", None),
    # ISO 639's two-letter code where there is one.
    ("arg", "an"),
    ("bel", "be"),
    ("deu", "de"),
    ("ger", "de"),
    ("afr_ZA", "af_ZA"),
    ("srp-Latn", "sr@latin"),
    ("sah", "sah"),
    ("fil", "fil"),
    # An individual language checked to be its macrolanguage in the data
    # (#3933).
    ("cmn", "zh"),
    ("cmn@hans", "zh_CN"),
    ("cmn-Hant", "zh_TW"),
    ("cmn_TW", "zh_TW"),
    ("zh@hans", "zh_CN"),
    ("kmr", "ku"),
    ("gug", "gn"),
    # ...whose usual script, CLDR's, is left out (#3928).
    ("gug-Latn", "gn"),
    ("ory-Orya", "or"),
    ("dgo", "doi"),
    ("kpv", "kv"),
    ("ory", "or"),
    ("bxr", "bua"),
    ("zlm", "ms"),
    ("zlm_arab", "ms@arabic"),
    # Mozilla's gom is in Latin script; kok, its macrolanguage, Devanagari.
    ("gom", "kok@latin"),
    ("gom@latin", "kok@latin"),
    ("gom-Deva", "kok"),
    ("gom@devanagari", "kok"),
    ("kok", "kok"),
    # Tarantino, written two ways.
    ("roa-tara", "nap@tara"),
    ("roa_tara", "nap@tara"),
    ("nap-x-tara", "nap@tara"),
    ("nap@tara", "nap@tara"),
    # Others CLDR aliases to a macrolanguage stay as they are: whether they're
    # one language isn't settled here.
    ("tw", "tw"),
    ("twi", "tw"),
    ("fat", "fat"),
    ("bcc", "bcc"),
    ("pnb", "pnb"),
    ("quz", "quz"),
    ("ekk", "ekk"),
    ("swh", "swh"),
    ("npi", "npi"),
    # Languages of their own.
    ("koi", "koi"),
    ("tl", "tl"),
    ("cnr", "cnr"),
    ("prs", "prs"),
    # ISO 639's codes for no particular language.
    ("und", None),
    ("zxx", None),
    ("mul_ZA", None),
    # Letters that only case-fold to ASCII letters: dotless i, long s, the Kelvin
    # sign, dotted capital I.
    ("sr@lat\u0131n", None),
    ("sr@\u017fatin", None),
    ("\u212aa", None),
    ("af@\u212aa", None),
    ("af_Z\u0130", None),
])
def test_normalise(code, expected):
    assert normalise_language(code) == expected


@pytest.mark.parametrize("code, why", [
    ("af", None),
    ("ber", None),
    ("mul", "special: Multiple languages"),
    ("zxx_ZA", "special: No linguistic content"),
    ("eml", "not an ISO 639 code"),
    ("fu", "not an ISO 639 code"),
    ("x!", "not an ISO 639 code"),
    ("pt-!!", "not a language code"),
])
def test_not_language(code, why):
    assert not_language(code) == why


def test_described():
    assert described(["mul", "fu"]) == \
        "mul (special: Multiple languages), fu (not an ISO 639 code)"


def test_overrides():
    overrides = {"no": "nb", "xxx": "", "pt": "pt_PT"}
    assert map_language("no", overrides) == "nb"
    assert map_language("xxx", overrides) is None
    assert map_language("pt", overrides) == "pt_PT"
    assert map_language("pt-rBR", overrides) == "pt_BR"
    assert map_language("de") == "de"


@pytest.fixture(scope="module")
def shipped():
    return load_sources()


@pytest.mark.parametrize("code, expected", [
    ("eml", "egl"),
    ("map-bms", "jv@bms"),
    ("roa-tara", "nap@tara"),
    ("nah", "nah"),
])
def test_mediawiki_codes(code, expected, shipped):
    blocks = {b.name: b for b in shipped}
    for name in ("mediawiki-1.46", "mediawiki-abusefilter-1.46"):
        assert map_language(code, blocks[name].languages) == expected


@pytest.mark.parametrize("qualifier, expected", [
    ("af", True),
    ("pt-rBR", True),
    ("b+sr+Latn", True),
    ("b+fr+Latn+CA", True),
    ("af-watch", False),
    ("fr-feminine", False),
    ("b+sr+Latn-television", False),
    ("en-rGB-land", False),
    ("en-rXC", False),
    ("ar-rXB", False),
    ("en-rXA", False),
    ("b+en+XA", False),
    ("b+ar+XB", False),
    ("b+en+XC", False),
    ("night", False),
])
def test_android_locale(qualifier, expected):
    assert is_android_locale(qualifier) == expected


update = test_pairing.update


def test_update_country_codes(update, tmp_path):
    po = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\nmsgid "Save"\nmsgstr "%s"\n'
    url = test_pairing.git_repo(tmp_path / "repo", {
        "po/cn.po": po % "保存", "po/ua.po": po % "Зберегти"})
    result = update(block("game", "git", url=url, files=["po/{lang}.po"]))
    assert result.exit_code == 0, result.output
    assert test_pairing.lookup("zh_CN", "Save") == ["保存"]
    assert test_pairing.lookup("uk", "Save") == ["Зберегти"]


def test_macrolanguages():
    """Each macrolanguage pair maps, and is one CLDR aliases or Malay's."""
    from babel.core import get_global
    aliases = get_global("language_aliases")
    for code, macrolanguage in MACROLANGUAGES.items():
        assert normalise_language(code) == macrolanguage + ("@latin" if code == "gom" else "")
        assert aliases.get(code, macrolanguage if code == "zlm" else None) == macrolanguage


@pytest.mark.parametrize("name, parts, scripts", [
    ("sat", ("sat", None, None, None), {"olck"}),
    ("sat_devanagari", ("sat", None, "deva", None), {"deva"}),
    ("mni_mtei", ("mni", None, "mtei", None), {"mtei"}),
    ("ja", ("ja", None, None, None), {"hani", "hira", "kana"}),
    ("zh_tw", ("zh", "tw", None, None), {"hani"}),
    ("ks_aran", ("ks", None, "aran", None), {"arab"}),
    ("be_tarask", ("be", None, None, "tarask"), {"cyrl"}),
    ("shi", ("shi", None, None, None), {"latn"}),
    ("qaa", ("qaa", None, None, None), None),
])
def test_scripts_of(name, parts, scripts):
    assert languages.stored_parts(name) == parts
    assert languages.scripts_of(name) == (frozenset(scripts) if scripts else None)


@pytest.mark.parametrize("word, code", [
    ("LATIN", "latn"), ("DEVANAGARI", "deva"), ("OL", "olck"), ("MEETEI", "mtei"),
    ("BENGALI", "beng"),  # codespell:ignore beng
    ("CJK", "hani"), ("GEORGIAN", "geor"), ("ROMAN", None)])
def test_word_script(word, code):
    assert languages.word_script(word) == code
