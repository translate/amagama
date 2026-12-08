#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Pair a monolingual translation file with its English by message id.

Monolingual formats (Android strings.xml, PHP and INI language files, JSON
message catalogues) keep each language in its own file, keyed by an id. A
reader gives each message's text, with no English; the English is the same
id in the template file.
"""

import fnmatch
import re

from translate.storage.aresource import AndroidResourceUnit
from translate.storage.base import TranslationStore, TranslationUnit
from translate.storage.jsonl10n import BaseJsonUnit
from translate.storage.po import pounit
from translate.storage.xliff import xliffunit
from translate.storage.xliff2 import Xliff2Unit


def text(unit):
    """A monolingual unit's text: some readers put it in target, some in
    source. XLIFF's source is the id, so a unit without a target has none."""
    if isinstance(unit, (xliffunit, Xliff2Unit)):
        return unit.target or ""
    return unit.target or unit.source


def english_text(unit):
    """A template unit's English: its text, or for JSON keyed by its English
    with the values left empty ({"Save the file": ""}), its key. Only a
    top-level key with white space reads as English, not an id."""
    found = text(unit)
    if found or not isinstance(unit, BaseJsonUnit):
        return found
    # The key as written; getid() adds a "." for each level.
    key = str(getattr(unit, "_item", "") or "")
    if unit.getid() == "." + key and key.strip() and re.search(r"\s", key):
        return key
    return found


def is_plural(unit):
    return any(len(getattr(value, "strings", [])) > 1 for value in (unit.source, unit.target))


# An Android plural's forms paired, English first: other, which Android
# requires of every language, and one where the language has it.
ANDROID_QUANTITIES = ("one", "other")


def android_quantities(unit):
    """An Android <plurals>'s text by quantity, or None for another unit.
    From its items: Translate Toolkit maps them to the plural tags of the
    file's language, which a fetched file doesn't name."""
    if not isinstance(unit, AndroidResourceUnit) or unit.xmlelement.tag != "plurals":
        return None
    return {item.get("quantity"): unit.get_xml_text_value(item)
            for item in unit.xmlelement.iterchildren("item")}


def excluded(unit, patterns):
    """Whether unit's id matches one of patterns (globs, compared without the
    leading "." JSON ids have)."""
    uid = unit.getid() or ""
    return any(fnmatch.fnmatchcase(uid.lstrip("."), pattern) for pattern in patterns)


def without_ids(store, patterns):
    """store, leaving out units whose ids match patterns."""
    store.units = [unit for unit in store.units if not excluded(unit, patterns)]
    return store


def language_segment(ids):
    """The position of the "."-separated id segment that is the same English
    language code in every one of a template's ids, or None."""
    split = [uid.split(".") for uid in ids]
    if not split:
        return None
    for position in range(min(len(segments) for segments in split)):
        values = {segments[position] for segments in split}
        if len(values) == 1 and re.fullmatch(r"en(?:[-_][A-Za-z0-9]+)*", values.pop()):
            return position
    return None


def without_segment(uid, position):
    segments = uid.split(".")
    return ".".join(segments[:position] + segments[position + 1:])


def paired_store(translation, template, exclude_ids=(), language_in_ids=False):
    """A store of English source and translated target units.

    Leaves out messages with no English or no text, plurals, and ids matching
    exclude_ids; plurals counts the plurals, which are skipped until they
    can be stored. An Android plural is paired by quantity instead
    (ANDROID_QUANTITIES), each form a unit. With language_in_ids, ids name their file's language (CLDR's
    main.de...., Rails' de....): the segment where the template's ids name
    English is left out of every id before they are matched.
    """
    def key(uid):
        return uid
    if language_in_ids:
        position = language_segment([unit.getid() or "" for unit in template.units])
        if position is not None:
            def key(uid):
                return without_segment(uid or "", position)
    english = {key(unit.getid()): unit for unit in template.units}
    store = TranslationStore()
    store.plurals = 0
    for unit in translation.units:
        if excluded(unit, exclude_ids) or unit.isheader():
            continue
        source = english.get(key(unit.getid()))
        if source is None:
            continue
        if is_plural(unit) or is_plural(source):
            source_forms, target_forms = android_quantities(source), android_quantities(unit)
            if source_forms is None or target_forms is None:
                store.plurals += 1
                continue
            for quantity in ANDROID_QUANTITIES:
                if source_forms.get(quantity) and target_forms.get(quantity):
                    paired = TranslationUnit(source_forms[quantity])
                    paired.target = target_forms[quantity]
                    store.addunit(paired)
            continue
        # PO keyed by id: an empty or fuzzy msgstr is untranslated, not its id.
        if isinstance(unit, pounit):
            target = unit.target if unit.istranslated() else ""
        else:
            target = text(unit)
        if not target or not english_text(source):
            continue
        paired = TranslationUnit(str(english_text(source)))
        paired.target = str(target)
        store.addunit(paired)
    return store
