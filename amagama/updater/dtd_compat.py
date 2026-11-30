#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""Read character references in DTD values as their characters, where
Translate Toolkit's reader doesn't; applied only while it needs it.

In a DTD entity's value, &#233; and &#xE9; are é (Mozilla's DTDs often
write a no-break space as &#160;). Translate Toolkit decodes &amp;, &quot;,
&apos; and a few numbers it lists, and keeps the rest as written (#3919).
Its list of entities is made to answer any character reference too; named
entities (&brandShortName;) stay, being references to other strings.
"""

import re

from translate.storage import dtd

_REFERENCE = re.compile(r"#(?:[xX]([0-9A-Fa-f]+)|([0-9]+))")


def _code(name):
    """The code point of a character reference's name (#233, #xE9), or None
    for a name that isn't one, or a character that can't be stored."""
    match = _REFERENCE.fullmatch(name) if isinstance(name, str) else None
    if not match:
        return None
    code = int(match[1], 16) if match[1] else int(match[2])
    # Leading zeros are allowed (&#000233;); a value past Unicode isn't.
    if code == 0 or code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
        return None
    return code


class _WithCharacterReferences(dict):
    """Entity names to code points, every character reference included."""

    def __contains__(self, name):
        return super().__contains__(name) or _code(name) is not None

    def __getitem__(self, name):
        if super().__contains__(name):
            return super().__getitem__(name)
        code = _code(name)
        if code is None:
            raise KeyError(name)
        return code


if dtd.unquotefromdtd('"souffl&#233; &#160; &#x1F600; &#000233;"') != "soufflé \u00a0 \U0001F600 é":
    dtd._DTD_NAME2CODEPOINT = _WithCharacterReferences(dtd._DTD_NAME2CODEPOINT)
