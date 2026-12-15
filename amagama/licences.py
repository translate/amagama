#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""SPDX licence expressions."""

import functools
import re

import spdx_license_list
from license_expression import LicenseSymbol, Licensing

from amagama.source_options import MALFORMED


@functools.cache
def spdx_licensing():
    """Current (non-deprecated) SPDX License List identifiers."""
    symbols = [LicenseSymbol(key, aliases=(key.lower(),))
               for key, licence in spdx_license_list.LICENSES.items()
               if not licence.deprecated_id]
    symbols += [LicenseSymbol(key, aliases=(key.lower(),), is_exception=True)
                for key, exception in spdx_license_list.EXCEPTIONS.items()
                if not exception.deprecated_id]
    return Licensing(symbols)


def normalise_licence(value):
    """Return value as a normalised SPDX expression, or raise ValueError."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("not a current SPDX licence expression: %r" % (value,))
    try:
        info = spdx_licensing().validate(value, strict=True)
    except MALFORMED as e:
        raise ValueError("not a current SPDX licence expression: %r" % value) from e
    if info.errors:
        raise ValueError("not a current SPDX licence expression: %s" % "; ".join(info.errors))
    return info.normalized_expression


def later_of(licence):
    """The -or-later id of licence, an -only one (GPL-3.0-only), or None."""
    if not licence or not licence.endswith("-only"):
        return None
    later = licence[:-len("-only")] + "-or-later"
    return later if later in spdx_license_list.LICENSES else None


def or_later(licence, texts):
    """licence (an -only id, GPL-3.0-only) as -or-later if a project's own
    declarations (texts) say "or later" for it: SPDX's GPL-3.0-or-later or
    the deprecated GPL-3.0+, GPLv3+ or "GPL v3 or later", or the licence
    notice "version 3 of the License, or (at your option) any later version"
    or "version 3 or later" in a text naming the licence. licence if they
    don't, or one says -only, or it has no -or-later (#3937)."""
    later = later_of(licence)
    if later is None:
        return licence
    base = licence[:-len("-only")]
    family, version = base.rsplit("-", 1)
    versions = {version, version.removesuffix(".0")}
    numbers = "(?:%s)" % "|".join(re.escape(number) for number in sorted(versions))
    start, end = r"(?<![\w.+-])", r"(?![\w.-])"
    only = re.compile(start + re.escape(base) + r"-only" + end, re.I)
    spdx = re.compile(start + re.escape(base) + r"(?:-or-later|\+)" + end, re.I)
    later_words = r"(?:\+|\s+or\s+(?:any\s+)?later)"
    short = re.compile(start + re.escape(family) + r"[-\s]?v?\s?" + numbers + later_words + end,
                       re.I)
    # Between words (_ in these patterns), a line break may carry a comment's
    # prefix (" * ", "# ").
    space = r"(?:\s|[*#;]|//)+"
    notice = re.compile(("version_%s(?:_of_the_License)?,?_or_\\(at_your_option\\)_any_later"
                         "_version" % numbers).replace("_", space), re.I)
    # "version 3 or later" says which licence only beside its name.
    named = re.compile(("version_%s_or_later\\b" % numbers).replace("_", space), re.I)
    found = False
    for text in texts:
        if only.search(text):
            return licence
        if spdx.search(text) or short.search(text):
            found = True
        elif any(_family_before(text, match.start(), named=pattern is named) == family
                 for pattern in (notice, named) for match in pattern.finditer(text)):
            found = True
    return later if found else licence


# A licence's name, as a notice or a declaration gives it.
_FAMILY_NAMES = re.compile(r"(Affero\s+General\s+Public|(?:Lesser|Library)\s+General\s+Public"
                           r"|General\s+Public|(?<![A-Za-z])A?L?GPL\b)", re.I)


def _family_before(text, position, named=False):
    """The GPL family of the licence named last before position in text,
    within a notice's length; with none named there, GPL (the notice's own
    words) or None if named (a bare "version 3 or later")."""
    found = None
    for found in _FAMILY_NAMES.finditer(text, max(0, position - 400), position):
        pass
    if found is None:
        return None if named else "GPL"
    name = re.sub(r"\s+", " ", found.group(1)).lower()
    if name.startswith("affero") or name == "agpl":
        return "AGPL"
    if name.startswith(("lesser", "library")) or name == "lgpl":
        return "LGPL"
    return "GPL"


class Inferred(str):
    """An SPDX expression infer_licence() read from a licence file's text,
    which the forge couldn't classify: a generated block marks it
    licence_inferred."""


# No licence, as the licence file couldn't be read this time: a block keeps
# the licence inferred before (generate.with_hand_licences()).
UNREAD = Inferred("")


# Between a distinctive text's words: any space, or a line's comment or
# markup ("# ", " * ", "== ").
_GAP = r"[\s#*>=_|`/-]+"


def _text(pattern):
    """pattern with its spaces matching _GAP, ignoring case."""
    return re.compile(pattern.replace(" ", _GAP), re.I | re.S)


# Each licence's distinctive text, by SPDX id: the title and version (with
# its date) at the head of the licence's own text, or the permissive ones'
# grant.
_LICENCE_TEXTS = {
    "GPL-1.0-only": _text(r"GNU GENERAL PUBLIC LICENSE Version 1, February 1989"),
    "GPL-2.0-only": _text(r"GNU GENERAL PUBLIC LICENSE Version 2, June 1991"),
    "GPL-3.0-only": _text(r"GNU GENERAL PUBLIC LICENSE Version 3, 29 June 2007"),
    "LGPL-2.0-only": _text(r"GNU LIBRARY GENERAL PUBLIC LICENSE Version 2, June 1991"),
    "LGPL-2.1-only": _text(r"GNU LESSER GENERAL PUBLIC LICENSE Version 2\.1, February 1999"),
    "LGPL-3.0-only": _text(r"GNU LESSER GENERAL PUBLIC LICENSE Version 3, 29 June 2007"),
    "AGPL-3.0-only": _text(r"GNU AFFERO GENERAL PUBLIC LICENSE Version 3, 19 November 2007"),
    "MPL-2.0": _text(r"Mozilla Public License,? (?:Version|v\.) 2\.0"),
    "Apache-2.0": _text(r"Apache License,? Version 2\.0, January 2004"),
    "EPL-2.0": _text(r"Eclipse Public License v 2\.0"),
    "BSL-1.0": _text(r"Boost Software License Version 1\.0 August 17th, 2003"),
    "MIT": _text(r"Permission is hereby granted, free of charge, to any person obtaining a copy "
                 r"of this software.{0,600}?The above copyright notice and this permission "
                 r"notice shall be included in all copies or substantial portions of the "
                 r"Software"),
    "ISC": _text(r"Permission to use, copy, modify, and(?:/or)? distribute this software for "
                 r"any purpose with or without fee is hereby granted, provided that the above "
                 r"copyright notice and this permission notice appear in all copies"),
    "Zlib": _text(r"Permission is granted to anyone to use this software for any purpose, "
                  r"including commercial applications, and to alter it and redistribute it "
                  r"freely"),
    "Unlicense": _text(r"This is free and unencumbered software released into the public domain"),
}
# The BSD licences' grant and conditions; a third forbids endorsing with
# the authors' names.
_BSD = _text(r"Redistribution and use in source and binary forms, with or without "
             r"modification, are permitted provided that the following conditions are met")
_BSD_CONDITIONS = (_text(r"Redistributions of source code must retain the above copyright notice"),
                   _text(r"Redistributions in binary form must reproduce the above copyright "
                         r"notice"))
_BSD_ENDORSE = _text(r"used to endorse or promote products derived from this software")
# Texts that make a recognised licence another one, or not one at all: BSD's
# advertising clause and X11's name clause, a clause or licence restricting
# use (Commons Clause, BUSL, SSPL, Elastic, Creative Commons' NonCommercial),
# BSD-3-Clause-Clear's patent clause.
_UNLIKE = _text(r"All advertising materials mentioning features or use of this software"
                r"|Except as contained in this notice, the name|Commons Clause"
                r"|Business Source License|Server Side Public License|Elastic License"
                r"|Attribution NonCommercial|CC BY NC|PATENT RIGHTS ARE GRANTED BY THIS LICENSE")
# The GNU licences' appendix on applying them, whose example notice says
# "or (at your option) any later version": not the project's own words.
_GNU_APPENDIX = re.compile(
    (r"How to Apply These Terms to Your New (?:Programs|Libraries).*?(?:"
     r"use the GNU (?:Lesser|Library) General Public License instead of this License\.?"
     r"(?: But first, please read <?https?://www\.gnu\.org/\S+?>?\.)?"
     r"|That's all there is to it!"
     r"|how to apply and follow the GNU AGPL, see <?https?://www\.gnu\.org/licenses/?>?\.?"
     r"|\Z)").replace(" ", r"\s+"), re.I | re.S)


# The version of infer_licence()'s rules: raised when they change, so an
# inference cached under other rules is made again (GitLab's cache).
INFERENCE = 2

# Licences whose own text names no GNU licence: one named beside it is a
# notice licensing the work, or part of it, otherwise (#4071). Named: the
# licence's full name or an acronym (GPLv3, LGPL-2.1), not "the general
# public".
_GNU_NAMED = re.compile(r"General\s+Public\s+Licen[cs]e|(?<![A-Za-z])A?L?GPL(?:v?\d|\b)", re.I)
_NAMES_NO_GNU = {"MIT", "ISC", "Zlib", "Unlicense", "BSL-1.0", "Apache-2.0", "BSD-2-Clause",
                 "BSD-3-Clause"}


def infer_licence(text):
    """The Inferred SPDX expression of the licence a licence file's text
    gives, or None if it gives none it surely recognises, or several.

    A licence's own text is recognised by what is distinctive in it
    (_LICENCE_TEXTS). A file of several licences' texts (a third party's
    beside the project's) gives none, but LGPL-3.0's beside the GPL-3.0 it
    adds to, which is how it's shipped; nor does a permissive licence's
    text in a file naming a GNU licence (FontForge's: BSD for its parts,
    GPL-3.0 or later for the whole). A GNU licence is -only unless the
    file says "or later" (or_later()), outside the licence's appendix on
    applying it. A file with no licence's text may be a notice that clearly
    names one (notice_licence()).
    """
    if not text or _UNLIKE.search(text):
        return None
    found = {licence for licence, pattern in _LICENCE_TEXTS.items() if pattern.search(text)}
    starts = [match.start() for match in _BSD.finditer(text)] + [len(text)]
    for start, end in zip(starts, starts[1:]):
        part = text[start:end]
        if all(condition.search(part) for condition in _BSD_CONDITIONS):
            found.add("BSD-3-Clause" if _BSD_ENDORSE.search(part) else "BSD-2-Clause")
    if found == {"LGPL-3.0-only", "GPL-3.0-only"}:
        found = {"LGPL-3.0-only"}
    if len(found) == 1 and found <= _NAMES_NO_GNU and _GNU_NAMED.search(text):
        return None
    if not found:
        notice = notice_licence(text)
        return Inferred(notice) if notice else None
    if len(found) != 1:
        return None
    return Inferred(or_later(found.pop(), [_GNU_APPENDIX.sub("", text)]))


# A notice's parts that aren't the licence's words.
_URL = re.compile(r"<?(?:https?|ftp)://[^\s<>()]+>?")
_SPDX_LINE = re.compile(r"SPDX-License-Identifier:[ \t]*([^\n]*?)[ \t]*(?:\*/|-->)?[ \t]*$", re.M)
# What makes a notice no clear licence of the whole work: an exception or
# added terms that aren't only a permission (permission_only()), terms that
# restrict, other licences, or parts licensed apart.
_NOT_CLEAR = re.compile(
    r"\bexceptions?\b|\bIn addition\b|additional\s+(?:permissions?|terms|restrictions?)"
    r"|linking[^.]{0,60}\b(?:allowed|permitted)"
    r"|\b(?:must|may|shall|can)\s*not\b|\bexcept\s+that\b|non-?commercial"
    r"|\bcommercial\s+(?:use|purposes?)|field[- ]of[- ]use|\bprohibit|\brestrict"
    r"|Creative\s+Commons|(?-i:\bCC[- ]?(?:BY|0)\b)|Open\s+Font\s+Licen[cs]e|(?-i:\bOFL\b)"
    r"|Artistic\s+Licen[cs]e|public\s+domain|proprietary|(?-i:\bWTFPL\b)"
    r"|different\s+licen[cs]es|third[- ]party"
    r"|\b(?:icons?|images?|artwork|fonts?|sounds?|documentation|docs|plugins?|librar(?:y|ies)"
    r"|binary|binaries|assets?|skins?|director(?:y|ies))\b[^.\n]{0,60}"
    r"\b(?:licen[cs]ed|(?:is|are)\s+(?:under|covered)|distributed\s+under)", re.I)
# A notice's sentences, and those of an exception that only grants a
# permission on top of the licence (linking with OpenSSL or independent
# modules, embedding a font), and the words such exceptions come with.
_SENTENCE = re.compile(r"(?<=[.!?:])\s+(?=[A-Z(\"'])")
_GRANT = re.compile(
    r"\b(?:give|gives|grant|grants|granted)\s+(?:you\s+)?(?:the\s+)?(?:additional\s+)?permission\b"
    r"|\bpermission\s+(?:is\s+(?:hereby\s+)?(?:also\s+)?granted|to\s+(?:link|combine|distribute"
    r"|embed|use|convey))|\b(?:is|are)\s+(?:also\s+)?(?:allowed|permitted)\b"
    r"|\bmay\s+(?:also\s+)?(?:link|combine|distribute|embed|convey)\b"
    r"|does\s+not\s+by\s+itself\s+cause\s+the\s+resulting\s+\w+\s+to\s+be\s+covered", re.I)
_GRANTS_WHAT = re.compile(r"\b(?:link\w*|combine[ds]?|combining|distribut\w*|embed\w*|us(?:e|ing)|convey\w*"
                          r"|cause\s+the\s+resulting)\b", re.I)
_EXCEPTION_WORDS = re.compile(
    r"You\s+must\s+obey\s+the\s+GNU\s+(?:\w+\s+)?General\s+Public\s+Licen[cs]e\s+in\s+all\s+respects"
    r"|you\s+may\s+extend\s+this\s+exception\s+to\s+your\s+version"
    r"|delete\s+this\s+exception\s+statement\s+from\s+your\s+version"
    r"|This\s+exception\s+does\s+not\s+(?:however\s+)?invalidate\s+any\s+other\s+reasons"
    r"|the\s+following\s+(?:special\s+)?exceptions?\s+(?:is|are)\s+added", re.I)
# The restricting words _NOT_CLEAR has, which a permission doesn't.
_RESTRICTING = re.compile(
    r"\b(?:must|may|shall|can)\s*not\b|\bcannot\b|\bexcept\s+that\b|non-?commercial"
    r"|\bcommercial\s+(?:use|purposes?)|field[- ]of[- ]use|\bprohibit|\brestrict|\bonly\s+(?:for|if)\b",
    re.I)
# Apache's notice says what its licence does, not more.
_APACHE_NOTICE = re.compile(r"you\s+may\s+not\s+use\s+this\s+file\s+except\s+in\s+compliance\s+with"
                            r"\s+the\s+License\.?", re.I)


def permission_only(text):
    """text without the sentences of exceptions that only grant a permission
    on top of the licence (and the words such an exception comes with): the
    licence is then the one named, without a WITH, as for a licence's own
    text with one. A sentence that restricts as well is kept."""
    kept = []
    for sentence in _SENTENCE.split(text):
        if _EXCEPTION_WORDS.search(sentence) and not _RESTRICTING.search(
                _EXCEPTION_WORDS.sub(" ", sentence)):
            continue
        if _GRANT.search(sentence) and _GRANTS_WHAT.search(sentence) \
                and not _RESTRICTING.search(sentence):
            continue
        kept.append(sentence)
    return " ".join(kept)


_VERSION = r"(?P<version>[1-3](?:\.[01])?)"
# A second version offered: "version 2 or (at your option) version 3".
_ALT = r"(?:\s+or\s+(?:\(at\s+your\s+option\)\s+)?(?:version\s+|v)?(?P<alt>[1-3](?:\.[01])?)\b)?"
_LATER_WORDS = r"(?P<later>\s*\+|-or-later|,?\s+or\s+(?:\(at\s+your\s+option\)\s+)?(?:any\s+)?later" \
    r"(?:\s+version)?)?"
_GNU_NAMES = {
    "AGPL": r"(?:GNU\s+)?Affero\s+General\s+Public\s+Licen[cs]e|(?-i:\bA-?GPL)",
    "LGPL": r"(?:GNU\s+)?(?:Lesser|Library)\s+General\s+Public\s+Licen[cs]e|(?-i:\bLGPL)",
    "GPL": r"(?:GNU\s+)?General\s+Public\s+Licen[cs]e|(?-i:\bGPL)",
}
_NAMED = "|".join("(?:%s)" % name for name in _GNU_NAMES.values())
# Each way a notice names a licence: (pattern, its family, or None for the
# family a GNU name in it gives, and its SPDX id given the version, or
# None for one that needs none).
_NOTICES = [(re.compile(pattern, re.I), family, spdx) for pattern, family, spdx in [
    # "GPLv2+", "GPL-2.0-or-later", "GNU General Public License, version 3".
    (r"(?P<name>%s)(?:[\s,]*(?:-\s*)?(?:version|ver\.|v\.?)?\s*-?\s*%s\b%s%s(?P<only>-only)?)?"
     % (_NAMED, _VERSION, _ALT, _LATER_WORDS), None, "{family}-{version}"),
    # "version 2 of the License, or (at your option) any later version".
    (r"(?:either\s+)?version\s+%s%s\s+of\s+the\s+(?:(?P<name>%s)|License)%s"
     % (_VERSION, _ALT, _NAMED, _LATER_WORDS), None, "{family}-{version}"),
    (r"Mozilla\s+Public\s+Licen[cs]e(?:,?\s*(?:version|v\.?)?\s*(?P<version>[12]\.[01]))?"
     r"|(?-i:\bMPL)(?:[- ]v?(?P<version2>[12]\.[01]))?", "MPL", "MPL-{version}"),
    (r"Apache\s+Licen[cs]e(?:,?\s*(?:version|v\.?)?\s*(?P<version>2(?:\.0)?)\b)?"
     r"|(?-i:\bApache)[- ](?P<version2>2\.0)", "Apache", "Apache-2.0"),
    (r"Eclipse\s+Public\s+Licen[cs]e(?:,?\s*(?:-\s*)?(?:version|v\.?)?\s*(?P<version>2\.0))?"
     r"|(?-i:\bEPL)(?:-(?P<version2>2\.0))?", "EPL", "EPL-2.0"),
    (r"Boost\s+Software\s+Licen[cs]e(?:,?\s*(?:-\s*)?(?:version\s*)?(?P<version>1\.0))?"
     r"|(?-i:\bBSL-(?P<version2>1\.0))", "BSL", "BSL-1.0"),
    (r"(?-i:\bBSD)(?:[- ](?P<version>[23])[- ]Clause)?|(?P<version2>[23])-clause\s+BSD"
     r"|(?P<simplified>Simplified|FreeBSD)\s+BSD|(?:New|Modified|Revised)\s+BSD",
     "BSD", "BSD-{version}-Clause"),
    (r"(?-i:\bMIT\b)(?![/-])(?:\s+Licen[cs]e)?", "MIT", None),
    (r"(?-i:\bISC)\s+Licen[cs]e", "ISC", None),
    (r"\bzlib\s+Licen[cs]e", "Zlib", None),
    (r"\bUnlicense\b", "Unlicense", None),
]]
# A notice's SPDX id by its family when it needs no version.
_UNVERSIONED = {"MIT": "MIT", "ISC": "ISC", "Zlib": "Zlib", "Unlicense": "Unlicense"}


def _gnu_family(name):
    """The GNU family ("GPL", "LGPL", "AGPL") of a name _GNU_NAMES matches."""
    return next(family for family, pattern in _GNU_NAMES.items()
                if re.fullmatch(pattern, name, re.I))


def _mentions(text):
    """(start, end, family, [SPDX ids offered] or None if no version) of
    each licence a notice names, in order; ValueError for one that can't be
    told (a version of no licence named, one SPDX doesn't have)."""
    found = []
    for pattern, family, spdx in _NOTICES:
        for match in pattern.finditer(text):
            groups = match.groupdict()
            named = family
            if named is None:
                if groups.get("name"):
                    named = _gnu_family(groups["name"])
                else:
                    named = _family_before(text, match.start(), named=True)
                    if named is None:
                        raise ValueError("a version of no licence named")
            version = groups.get("version") or groups.get("version2")
            if family == "BSD":
                version = version or ("2" if groups.get("simplified") else
                                      "3" if match.group(0)[:1].isalpha() and not
                                      match.group(0).startswith("BSD") else None)
            if spdx is None:
                ids = [_UNVERSIONED[named]]
            elif version is None:
                ids = None
            else:
                versions = [version] + ([groups["alt"]] if groups.get("alt") else [])
                ids = []
                for number, value in enumerate(versions):
                    value = value if "." in value or named not in _GNU_NAMES else value + ".0"
                    licence = spdx.format(family=named, version=value)
                    if named in _GNU_NAMES:
                        later = groups.get("later") and number == len(versions) - 1
                        licence += "-or-later" if later else "-only"
                    if licence not in spdx_license_list.LICENSES:
                        raise ValueError("not an SPDX licence: %s" % licence)
                    ids.append(licence)
            found.append((match.start(), match.end(), named, ids))
    # Of overlapping mentions, the first and longest.
    found.sort(key=lambda mention: (mention[0], mention[0] - mention[1]))
    kept = []
    for mention in found:
        if not kept or mention[0] >= kept[-1][1]:
            kept.append(mention)
    return kept


def without_exceptions(expression):
    """A normalised SPDX expression without its WITH exceptions: each of
    SPDX's is a permission added to its licence, as permission_only()
    takes those a notice words."""
    return normalise_licence(re.sub(r"\s+WITH\s+[\w.+-]+", "", expression))


def notice_licence(text):
    """The SPDX expression a licence notice clearly gives, or None.

    Its SPDX-License-Identifier lines, if any, must agree, and agree with
    what its words say. Those must name each licence with its version where
    versions matter ("GPLv2+", "GNU General Public License version 3",
    "Apache License, Version 2.0", "MIT License"): "or later" or "+" is
    -or-later, a plain version -only. Several licences are a choice (OR)
    only when one sentence offers them ("GPLv2 or GPLv3"), not across a
    table's cells or a list's items (each part's own). An exception that
    only grants a permission (permission_only()) leaves the licence named.
    Not clear, so none: a licence named without its version, other
    exceptions or added terms, terms that restrict, other licences or parts
    licensed apart.
    """
    text = _URL.sub(" ", text)
    declared = set()
    for match in _SPDX_LINE.finditer(text):
        try:
            declared.add(without_exceptions(normalise_licence(match.group(1))))
        except ValueError:
            return None
    words = permission_only(_APACHE_NOTICE.sub(" ", _SPDX_LINE.sub(" ", text)))
    if len(declared) > 1 or _NOT_CLEAR.search(words):
        return None
    try:
        mentions = _mentions(words)
    except ValueError:
        return None
    versioned = [mention for mention in mentions if mention[3]]
    families = {mention[2] for mention in versioned}
    if any(mention[3] is None and mention[2] not in families for mention in mentions):
        return None
    first = {}
    for mention in versioned:
        for licence in mention[3]:
            first.setdefault(licence, mention)
    stated = None
    if len(first) == 1 or len({id(mention) for mention in first.values()}) == 1:
        stated = " OR ".join(first)
    elif first:
        end = max(mention[1] for mention in first.values())
        span = words[min(mention[0] for mention in first.values()):end]
        # "A or B", or "A, B, or ..." (a choice the list goes on with). Not
        # across a table's cells or a list's items: each part's own licence.
        offered = re.search(r"\bor\b", span) or re.match(r"[\s(),]*or\b", words[end:])
        if offered and not re.search(r"\band\b(?!/)|[.;:!?](?:\s|$)|\||\n[ \t]*(?:[-*+]|\d+\.)\s"
                                     r"|</?(?:td|th|tr|li)\b|<br\s*/?>", span, re.I):
            stated = " OR ".join(first)
        else:
            return None
    if stated:
        stated = normalise_licence(stated)
    if declared and stated and declared != {stated}:
        return None
    return stated or (declared.pop() if declared else None)
