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
