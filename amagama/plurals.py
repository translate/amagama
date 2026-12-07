#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""Plural messages as amaGama stores them (#3351).

A plural (PO msgid_plural, Qt numerus, XLIFF gettext plurals) has a singular
and a plural English text and a translation for each of the target
language's forms. It's stored as two ordinary translations, so a lookup by
either English text finds it: the singular with the form for one, the plural
with the form the language uses for most counts. Both keep all the forms, in
the file's order, and how many the language has.
"""

import collections
import functools
import gettext
import logging
import re

from translate.lang import data

# The counts a form is chosen over: the plural English is for "%d files" with
# any of them.
COUNTS = range(2, 1001)


@functools.lru_cache(maxsize=256)
def _forms_of(expression):
    """(form for one, form for most counts) under a Plural-Forms expression;
    None if it isn't one."""
    try:
        plural = gettext.c2py(expression)
        counts = collections.Counter(int(plural(n)) for n in COUNTS)
        one, most = int(plural(1)), counts.most_common(1)[0][0]
        return (one, most) if one >= 0 and most >= 0 else None
    except (ValueError, ArithmeticError, RecursionError, TypeError):
        return None


# More plural forms than any header means: CLDR's six categories (zero, one,
# two, few, many, other) and a few forms a team adds for single numbers. A
# header claiming more is broken (and might not fit the nplurals column).
MAX_NPLURALS = 10
# CLDR's categories: a header past them is accepted, with a warning to check it.
CLDR_NPLURALS = 6

log = logging.getLogger(__name__)


def _table_rule(lang):
    """(nplurals, expression) of lang in Translate Toolkit's table, trying it
    as given, with its region in capitals, and simpler codes."""
    code = str(lang or "")
    candidates = [code]
    base, _, region = code.partition("_")
    if region:
        candidates.append("%s_%s" % (base, region.upper()))
    while code:
        simpler = data.simplercode(code)
        if not simpler or simpler == code:
            break
        candidates.append(simpler)
        code = simpler
    for candidate in candidates:
        found = data.languages.get(candidate)
        if found:
            return int(found[1]), found[2]
    return None


def rule(store, lang):
    """(nplurals, expression) for store's plurals: its Plural-Forms header if
    it has one that works, else lang's in Translate Toolkit's table; None if
    neither is known."""
    getheaderplural = getattr(store, "getheaderplural", None)
    if getheaderplural:
        nplurals, expression = getheaderplural()
        try:
            # Missing (plural= alone gives None), empty or not a whole number:
            # the header doesn't work (#3942).
            count = int(nplurals)
        except (TypeError, ValueError):
            count = None
        forms = _forms_of(expression) if expression and count else None
        # Only one whose forms are among its nplurals, of a language's number
        # of them; past CLDR's, a warning shows the file to check.
        if forms and 0 < count and max(forms) < count:
            name = getattr(store, "filename", None) or "a file"
            if count > MAX_NPLURALS:
                log.warning("%s: Plural-Forms nplurals=%s is more than any language has; "
                            "using the language's rule.", name, nplurals)
                return _table_rule(lang)
            if count > CLDR_NPLURALS:
                log.warning("%s: Plural-Forms nplurals=%s is more than CLDR's %d plural "
                            "categories; check it.", name, nplurals, CLDR_NPLURALS)
            return count, expression
    return _table_rule(lang)


def entries(unit, plural_rule):
    """The (source, target) pairs to store for a plural unit, and its forms
    and nplurals; None for a unit that isn't a plural."""
    try:
        targets = getattr(unit.target, "strings", None)
    except ValueError:
        return None
    sources = getattr(unit.source, "strings", None) or [str(unit.source)]
    # Only a plural has more than one form (whatever the store's hasplural()).
    if not targets or len(targets) < 2:
        return None
    forms = [str(form) for form in targets]
    one, most = (_forms_of(plural_rule[1]) if plural_rule else None) or (0, 1)
    # A form the file hasn't (fewer than its rule has) leaves its pair out,
    # rather than pairing another form.
    pairs = [(str(sources[0]), forms[one])] if one < len(forms) else []
    # Qt numerus has one English text: the singular pair only.
    if len(sources) > 1 and str(sources[1]) != str(sources[0]) and most < len(forms):
        pairs.append((str(sources[1]), forms[most]))
    nplurals = plural_rule[0] if plural_rule else len(forms)
    # Unknown, rather than a count no language has.
    return pairs, forms, nplurals if nplurals <= MAX_NPLURALS else None



def is_form_for_one(lang, forms, text):
    """Whether text is a plural's form for one, under lang's rule, stored as
    its singular's translation; not where that's also the form for most
    counts (a language with one form), which keeps the count, nor where the
    two forms have the same text, which is then the plural's too (#3891)."""
    if not forms or len(forms) < 2:
        return False
    rule = _table_rule(lang)
    one, most = (_forms_of(rule[1]) if rule else None) or (0, 1)
    return (one != most and one < len(forms) and forms[one] == text
            and (most >= len(forms) or forms[most] != text))


# The whole numbers CLDR's categories are found with: those to a thousand, and
# the powers of ten and millions some rules single out (French's "many").
_CLDR_COUNTS = (list(range(0, 1001)) + [10 ** k for k in range(4, 10)]
                + [k * 10 ** 6 for k in range(2, 11)])


@functools.lru_cache(maxsize=1024)
def cldr_forms(lang):
    """How many of CLDR's plural categories whole numbers reach in lang (a
    stored language name: pt_br, sr_latin), or None if Babel doesn't know it.
    Categories only fractions reach (Russian's other) aren't forms projects
    translate."""
    from babel import Locale, UnknownLocaleError
    base, _, rest = str(lang or "").partition("_")
    candidates = ([base + "_" + rest.upper()] if re.fullmatch(r"[A-Za-z]{2}|\d{3}", rest)
                  else []) + [base]
    for candidate in candidates:
        try:
            locale = Locale.parse(candidate)
        except (ValueError, TypeError, UnknownLocaleError):
            continue
        return len({locale.plural_form(n) for n in _CLDR_COUNTS})
    return None


def _placeholders(text):
    """text's printf and brace placeholders, each with how often it's used
    (an ICU plural or select as its argument), and the printf ones its ICU
    branches use."""
    from amagama.unit_checks import _braces, _printf_parts
    found, _, used = _printf_parts(text)
    return found + collections.Counter(_braces(text)), set(used or ())


def keeps_placeholders(forms, source):
    """Whether every form has all of source's placeholders, as often, and
    those its ICU branches use."""
    wanted, wanted_used = _placeholders(source)
    for form in forms:
        found, used = _placeholders(form)
        # A form's ICU branches use theirs as often as its counts need.
        found += collections.Counter({name: max(wanted[name], 1) for name in used})
        if wanted - found or not wanted_used <= set(found):
            return False
    return True


def accepted_counts(lang):
    """The numbers of plural forms widely used for lang: its CLDR categories
    whole numbers reach, and its gettext rule's (Translate Toolkit's table).
    French has both 3 and 2; a language neither knows has none."""
    rule = _table_rule(lang)
    return frozenset(count for count in (cldr_forms(lang), rule and rule[0])
                     if count is not None)


def choose(candidates, lang, source):
    """The index of the forms to keep of candidates (lists of forms brought
    for one translation of source, in import order): those as many as a
    count accepted for the language (accepted_counts(), any of them alike),
    then those whose every form keeps source's placeholders, then the first
    (#3955)."""
    accepted = accepted_counts(lang)
    return min(range(len(candidates)), key=lambda i: (
        bool(accepted) and len(candidates[i]) not in accepted,
        not keeps_placeholders(candidates[i], source), i))
