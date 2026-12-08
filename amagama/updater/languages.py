#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Turn the language codes sources use into canonical POSIX locale codes.

Sources write the same language many ways: BCP 47 (pt-BR, sr-Latn,
zh-Hans), Android resource qualifiers (pt-rBR, b+sr+Latn), POSIX (pt_BR,
sr@latin), with a region the source always adds (af-ZA). This gives one
form - language, optional _REGION, optional @variant - as GNOME, KDE and the
Translation Project use, with ISO 639's shortest code for the language, or
its macrolanguage's for the languages MACROLANGUAGES lists (cmn is zh).
"""

import collections
import functools
import re

import pycountry
from babel import Locale
from babel.core import get_global

# Codes ISO 639 replaced.
RENAMED = {"iw": "he", "in": "id", "ji": "yi", "jw": "jv", "mo": "ro",
           # ISO 639-1's Bihari, retired for ISO 639-5's collective.
           "bh": "bih"}

# Codes a translation platform gives languages that have no ISO 639-1 code,
# none of them an ISO 639 code: Crowdin's (its language table) (#3947).
PLATFORM_CODES = {"me": "cnr", "ns": "nso", "ry": "rue"}

# Countries' codes that some projects name their files by (cn.po, ua.po,
# jp.json), none of them an ISO 639 language: the country's language.
COUNTRY_CODES = {"cn": "zh_CN", "cz": "cs", "dk": "da", "gr": "el", "jp": "ja", "np": "ne",
                 "ua": "uk", "vn": "vi"}


@functools.cache
def _two_letter_codes():
    """ISO 639-2/3 codes (and 639-2's bibliographic ones) to their 639-1 code."""
    codes = {}
    for language in pycountry.languages:
        if hasattr(language, "alpha_2"):
            codes[language.alpha_3] = language.alpha_2
            if hasattr(language, "bibliographic"):
                codes[language.bibliographic] = language.alpha_2
    return codes


# Individual languages stored under their macrolanguage's code: pairs CLDR
# aliases (but zlm, which it doesn't) whose two codes were both stored, and
# checked to be the same language and script in the data, translations of
# common words agreeing (#3933). CLDR aliases many more (tw to ak, pnb to
# lah); whether two codes name one language is often a linguistic or
# political question, so those stay apart. Add a pair only after the same
# check.
MACROLANGUAGES = {
    "bxr": "bua",  # Russia Buriat (MediaWiki)
    "cmn": "zh",   # Mandarin (Fedora's MATE, Crowdin)
    "dgo": "doi",  # Dogri (LibreOffice)
    "gom": "kok",  # Goan Konkani: Mozilla's is Latin, kok Devanagari (IMPLIED_SCRIPTS)
    "gug": "gn",   # Paraguayan Guarani (LibreOffice, Fedora's MATE, Weblate)
    "kmr": "ku",   # Northern Kurdish, Kurmanji (Crowdin)
    "kpv": "kv",   # Komi-Zyrian (Mozilla)
    "ory": "or",   # Odia (WordPress)
    "zlm": "ms",   # Malay (Minecraft's zlm_arab, Malay in Jawi)
}


@functools.cache
def _special_codes():
    """ISO 639's codes for no particular language: uncoded, multiple,
    undetermined, no linguistic content."""
    return {language.alpha_3 for language in pycountry.languages
            if getattr(language, "type", None) == "S"}


@functools.cache
def _iso_codes():
    """ISO 639's two- and three-letter codes: ISO 639-3's languages and
    ISO 639-5's collective codes (son, Songhai languages), which translators
    use too."""
    return ({language.alpha_3 for language in pycountry.languages}
            | {family.alpha_3 for family in pycountry.language_families}
            | set(_two_letter_codes().values()))


@functools.cache
def _individual_codes():
    """ISO 639-3's codes alone: an extended language subtag is one of these."""
    return {language.alpha_3 for language in pycountry.languages}


# ISO 639-3's retired codes, {code: retirements.Retirement}: use_retirements().
_RETIRED = {}
# SIL's Ret_Reason codes.
RETIRED_REASONS = {"C": "changed", "D": "a duplicate", "M": "merged", "N": "never in use",
                   "S": "split"}


def use_retirements(table):
    """Recognise the retired codes of a retirements.load() table."""
    _RETIRED.clear()
    _RETIRED.update(table)


def retirement(code):
    """The retirement of the code code's language is in, or None."""
    return _RETIRED.get(re.split(r"[-_@+]", code.strip().removeprefix("b+"))[0].lower())


def _language(lang):
    """lang's current code, or None if it isn't a language's. A retired
    code with one successor is that; one split or never in use stays."""
    lang = _short(lang)
    if lang in _special_codes():
        return None
    if lang in _iso_codes():
        return lang
    retired = _RETIRED.get(lang)
    if retired is None:
        return None
    if retired.reason in "CDM" and len(retired.successors) == 1:
        successor = _short(retired.successors[0])
        return successor if successor in _iso_codes() else None
    return lang


def _short(lang):
    """lang's current code, two letters where ISO 639-1 has one, and its
    macrolanguage's where MACROLANGUAGES gives it."""
    lang = RENAMED.get(lang, lang)
    lang = PLATFORM_CODES.get(lang, lang)
    lang = _two_letter_codes().get(lang, lang)
    return MACROLANGUAGES.get(lang, lang)

# A language's usual script is left out: sr-Cyrl is sr. Any other script
# becomes a POSIX @modifier, so text in two scripts of one language stays
# apart: sr-Latn is sr@latin, aeb-Latn aeb@latin. The usual script is CLDR's
# likely one (usual_script()), but where projects write the language in
# another: Crimean Tatar's is Latin, not Cyrillic (#3928), as are
# Karakalpak's and Tachelhit's (#3929).
USUAL_SCRIPTS = {"crh": "latn", "kaa": "latn", "shi": "latn"}


@functools.cache
def _likely_scripts():
    """CLDR's likely script of each language, as a lower-case ISO 15924 code."""
    scripts = {}
    for language, likely in get_global("likely_subtags").items():
        parts = likely.split("_")
        if "_" not in language and len(parts) > 1 and len(parts[1]) == 4:
            scripts[language] = parts[1].lower()
    return scripts


def usual_script(lang):
    """lang's usual script, a lower-case ISO 15924 code, or None if unknown."""
    return USUAL_SCRIPTS.get(lang) or _likely_scripts().get(lang)


# Unicode character names' first words (amagama.unit_checks.script()) for
# a script whose CLDR name starts otherwise, or which starts several (#3929).
SCRIPT_WORDS = {"BENGALI": "beng",  # codespell:ignore beng
                "CANADIAN": "cans", "CJK": "hani", "IDEOGRAPHIC": "hani",
                "KATAKANA-HIRAGANA": "kana", "HENTAIGANA": "hira", "LISU": "lisu",
                "MANDAIC": "mand", "MEETEI": "mtei", "MIAO": "plrd", "NUSHU": "nshu",
                "ORIYA": "orya", "SAURASHTRA": "saur", "WARANG": "wara", "OL": "olck",
                "GEORGIAN": "geor"}

# Scripts whose text is in several of Unicode's: Japanese is kanji and kana.
SCRIPT_SETS = {"jpan": {"hani", "hira", "kana"}, "kore": {"hang", "hani"}, "hans": {"hani"},
               "hant": {"hani"}, "hanb": {"hani", "bopo"}, "kana": {"hani", "hira", "kana"},
               "hira": {"hani", "hira", "kana"}, "aran": {"arab"}}

# A language in another script that has a code of its own: Kurdish in
# Arabic script is Sorani (#3929).
SCRIPT_LANGUAGES = {("ku", "arab"): "ckb"}


@functools.cache
def _word_scripts():
    words = collections.defaultdict(set)
    for code, name in Locale("en").scripts.items():
        if re.fullmatch(r"[A-Z][a-z]{3}", code):
            words[name.upper().split(" ")[0].replace("\u2019", "")].add(code.lower())
    found = {word: codes.pop() for word, codes in words.items() if len(codes) == 1}
    found.update(SCRIPT_WORDS)
    return found


def word_script(word):
    """The lower-case ISO 15924 code of the script a Unicode character name's
    first word (LATIN, OL, CJK) gives, or None."""
    return _word_scripts().get(word)


def stored_parts(name):
    """A stored language's (language, region, script, variant), each but the
    first None if absent: sr_latin is ("sr", None, "latn", None)."""
    lang, *rest = name.split("_")
    region = script = variant = None
    for part in rest:
        if part in _script_codes():
            script = _script_codes()[part]
        elif re.fullmatch(r"[a-z]{2}|\d{3}", part) and region is None:
            region = part
        else:
            variant = part
    return lang, region, script, variant


@functools.lru_cache(maxsize=4096)
def scripts_of(name):
    """The scripts a stored language's text is written in (a set of
    lower-case ISO 15924 codes), or None if unknown."""
    lang, region, script, _ = stored_parts(name)
    script = script or usual_script(lang)
    if lang == "zh" and region in CHINESE_REGIONS:
        script = "hant"
    return frozenset(SCRIPT_SETS.get(script, {script})) if script else None


# The script a code's text is in when it names none, where that isn't the
# script of the code it becomes: Mozilla's gom (Goan Konkani, CLDR's kok) is
# Romi Konkani, in Latin script; kok is Devanagari (#3933).
IMPLIED_SCRIPTS = {"gom": "latn"}

# Scripts written by name in a modifier; others by their lower-case code.
SCRIPT_NAMES = {"latn": "latin", "cyrl": "cyrillic", "arab": "arabic", "deva": "devanagari"}

# Names a modifier gives a script besides its code and CLDR's English name
# (Ol Chiki is olchiki): KDE's mni@bengali, Tux Paint's kok@roman (#3928).
SCRIPT_ALIASES = {"bengali": "beng", "roman": "latn"}  # codespell:ignore beng

# A language's variants' other spellings: sr@ije is sr@ijekavian (#3928).
VARIANT_ALIASES = {"sr": {"ije": "ijekavian"}}


@functools.cache
def _script_codes():
    """{name or code, lower-case letters only: ISO 15924 code} of every script
    CLDR names."""
    codes = {}
    for code, name in Locale("en").scripts.items():
        # Hans and Hant are named Simplified and Traditional, words a
        # variant could be.
        if re.fullmatch(r"[A-Z][a-z]{3}", code) and code not in ("Hans", "Hant"):
            codes[re.sub(r"[^a-z]", "", name.lower())] = code.lower()
    codes.update({code.lower(): code.lower() for code in Locale("en").scripts
                  if re.fullmatch(r"[A-Z][a-z]{3}", code)})
    codes.update({name: code for code, name in SCRIPT_NAMES.items()})
    codes.update(SCRIPT_ALIASES)
    return codes

# BCP 47's extended language subtags follow these: zh-yue is yue.
EXTLANG_PREFIXES = {"ar", "kok", "lv", "ms", "sgn", "sw", "uz", "zh"}
# Extended subtags kept as their prefix: Chinese software is translated into
# written Mandarin, so zh-cmn is zh.
EXTLANG_AS_PREFIX = {"zh": {"cmn"}}

# BCP 47's grandfathered tags with a language's code.
GRANDFATHERED = {
    "art-lojban": "jbo", "i-ami": "ami", "i-bnn": "bnn", "i-hak": "hak", "i-klingon": "tlh",
    "i-lux": "lb", "i-navajo": "nv", "i-pwn": "pwn", "i-tao": "tao", "i-tay": "tay",
    "i-tsu": "tsu", "no-bok": "nb", "no-nyn": "nn", "sgn-be-fr": "sfb", "sgn-be-nl": "vgt",
    "sgn-ch-de": "sgg", "zh-guoyu": "zh", "zh-hakka": "hak", "zh-min-nan": "nan",
    "zh-xiang": "hsn",
}

# Codes for a variety that has no code of its own, written two ways: Tarantino
# is Wikipedia's roa-tara, MediaWiki's nap-x-tara (#3933).
VARIETIES = {"roa-tara": "nap@tara", "nap-x-tara": "nap@tara", "roa@tara": "nap@tara"}

# Chinese scripts are left to the region: their usual one if there's none.
CHINESE = {"hans": "CN", "hant": "TW"}
# Regions whose Chinese is in traditional characters.
CHINESE_REGIONS = {"tw", "hk", "mo"}

VARIANTS = {"valencia": "@valencia", "tarask": "@tarask"}

# A POSIX locale's codeset: a charset's name, so fr.bak isn't one.
CODESET = (r"(?:utf-?(?:8|16|32)|iso-?8859-?\d{1,2}|koi8-?[a-z]|cp\d{3,4}|windows-?\d{3,4}"
           r"|euc-?[a-z]{2}|gb\d+|gbk|big5|shift_jis|sjis|tis-?620|ascii)")

# language[_territory][.codeset][@modifier]; the codeset (de_DE.UTF-8) is
# left out.
_POSIX = re.compile(r"^(?P<lang>[a-z]{2,3})(?:_(?P<region>[A-Za-z]{2}|\d{3}))?"
                    r"(?:\.%s)?(?:@(?P<modifier>[a-z]+))?$" % CODESET, re.IGNORECASE)


def normalise_language(code):
    """The canonical form of code, or None if it isn't a language code."""
    code = code.strip()
    # Language codes are ASCII; lower() and IGNORECASE would take the Kelvin
    # sign for k and a dotless i for i.
    if not code.isascii():
        return None
    if code.lower().replace("_", "-") in VARIETIES:
        return VARIETIES[code.lower().replace("_", "-")]
    if code.lower() in COUNTRY_CODES:
        return COUNTRY_CODES[code.lower()]
    match = _POSIX.match(code)
    if match and match["lang"].lower() in COUNTRY_CODES and _language(match["lang"].lower()) is None:
        # A country's code with a region, gr_GR: the language with that
        # region (el_GR); cn_TW is zh_TW.
        language = COUNTRY_CODES[match["lang"].lower()].split("_")[0]
        match = _POSIX.match(language + code[len(match["lang"]):])
    if match:
        original = match["lang"].lower()
        lang = _language(original)
        if lang is None:
            return None
        region = "_" + match["region"].upper() if match["region"] else ""
        modifier = match["modifier"].lower() if match["modifier"] else ""
        modifier = modifier or IMPLIED_SCRIPTS.get(original, "")
        # A script in any spelling (GNOME's sr@Latn, KDE's mni@bengali); the
        # usual one is left out: uz@latin is uz. Chinese's is the region's.
        script = _script_codes().get(modifier)
        if lang == "zh" and script in CHINESE:
            region, modifier = region or "_" + CHINESE[script], ""
        elif script:
            modifier = "" if script == usual_script(lang) else SCRIPT_NAMES.get(script, script)
        else:
            modifier = VARIANT_ALIASES.get(lang, {}).get(modifier, modifier)
        return lang + region + ("@" + modifier if modifier else "")
    if code[:2].lower() == "b+":  # Android BCP 47 qualifier
        code = code[2:].replace("+", "-")
    tag = code.lower().replace("_", "-")
    if tag in GRANDFATHERED:
        return normalise_language(GRANDFATHERED[tag])
    parts = re.split(r"[-_]", code)
    lang = parts.pop(0).lower()
    if not re.fullmatch(r"[a-z]{2,3}", lang):
        return None
    extlang = parts[0].lower() if parts and len(parts[0]) == 3 else ""
    if lang in EXTLANG_PREFIXES and extlang in _individual_codes() and _language(extlang) \
            and extlang not in EXTLANG_AS_PREFIX.get(lang, ()):
        lang = parts.pop(0).lower()
    original = lang
    lang = _language(lang)
    if lang is None:
        return None
    script = region = modifier = ""
    for part in parts:
        if re.fullmatch(r"[A-Za-z]{4}", part) and not script and not region:
            script = part.lower()
        elif re.fullmatch(r"r?[A-Za-z]{2}|\d{3}", part) and not region:
            region = part[-2:].upper() if not part.isdigit() else part
        elif part.lower() in VARIANTS:
            modifier = VARIANTS[part.lower()]
        elif re.fullmatch(r"[A-Za-z0-9]{3,8}", part):
            continue  # other variants (Mozilla's ja-JP-mac): keep the rest
        else:
            return None
    script = script or IMPLIED_SCRIPTS.get(original, "")
    if lang == "zh" and script in CHINESE:
        region = region or CHINESE[script]
    elif script and script != usual_script(lang):
        modifier = "@" + SCRIPT_NAMES.get(script, script)
    return lang + ("_" + region if region else "") + modifier


def not_language(code):
    """Why code isn't a language code, or None if it is one."""
    if normalise_language(code) is not None:
        return None
    lang = re.split(r"[-_@+]", code.strip().removeprefix("b+"))[0].lower()
    special = pycountry.languages.get(alpha_3=lang) if len(lang) == 3 else None
    if special and special.alpha_3 in _special_codes():
        return "special: %s" % special.name
    if re.fullmatch(r"[a-z]{2,3}", lang) and _short(lang) in _iso_codes():
        return "not a language code"
    return "not an ISO 639 code"


def described_retired(codes):
    """{retired code: the code used} in words, for a log."""
    found = []
    for code, used in sorted(codes.items()):
        retired = retirement(code)
        what = "retired %s, %s" % (retired.date, RETIRED_REASONS.get(retired.reason,
                                                                     retired.reason))
        if retired.successors:
            what += " (%s)" % ", ".join(retired.successors)
        found.append("%s (%s; %s)" % (code, what, "now " + used if used != code.lower()
                                      else "kept: a block's languages can map it"))
    return ", ".join(found)


def described(codes):
    """codes that aren't languages, each with why."""
    return ", ".join("%s (%s)" % (code, not_language(code) or "not a language code")
                     for code in codes)


def map_language(code, overrides=None):
    """A block's language code in canonical form, after its own overrides.

    An override to "" skips the language; returns None for that and for
    codes that aren't languages.
    """
    if overrides and code in overrides:
        return overrides[code] or None
    return normalise_language(code)


# Android's pseudo-locales (en-rXA, b+en+XA): generated test text, not
# translations.
ANDROID_PSEUDO = {"en_XA", "ar_XB", "en_XC"}

_ANDROID_LOCALE = re.compile(r"^(?:[a-z]{2,3}(?:-r[A-Z]{2})?|b\+[a-z]{2,3}(?:\+[A-Za-z0-9]{2,8})*)$")


def is_android_locale(qualifier):
    """Whether a values- directory's qualifier is a locale alone.

    values-af-watch and values-fr-feminine hold variants for a device or
    grammatical gender, keyed like values-af but with other English.
    """
    return bool(_ANDROID_LOCALE.match(qualifier)) \
        and normalise_language(qualifier) not in ANDROID_PSEUDO
