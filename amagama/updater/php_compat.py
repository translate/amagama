#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""Read PHP's double-quoted strings as PHP does, where phply (Translate
Toolkit's PHP parser) doesn't; applied only while phply needs it.

phply decodes \\n \\r \\t \\" \\x and \\\\, and drops the backslash of any other
escape: "\\101" (octal A) reads as "101", "\\u{e9}" as "u{e9}" (#3918). PHP
decodes \\n \\t \\r \\v \\e \\f \\\\ \\$ \\", octal \\NNN, hex \\xHH and \\u{...},
and keeps any other backslash as it is ("\\'", "\\q"). Octal and hex give
bytes: a run of them is UTF-8 ("\\xc3\\xa9" is é), or stays as written if it
isn't, as amaGama keeps PO's.
"""

import re

try:
    from phply import phpparse
except ImportError:
    # PHP is an optional reader (Translate Toolkit's php extra): without
    # phply there's nothing to patch.
    phpparse = None

_SIMPLE = {"n": "\n", "t": "\t", "r": "\r", "v": "\v", "e": "\x1b", "f": "\f",
           "\\": "\\", "$": "$", '"': '"'}
_ESCAPE = re.compile(r"""\\(?:
    (?P<bytes>(?:[0-7]{1,3}|x[0-9A-Fa-f]{1,2})(?:\\(?:[0-7]{1,3}|x[0-9A-Fa-f]{1,2}))*)
    | u\{(?P<code>[0-9A-Fa-f]+)\}
    | (?P<simple>[ntrvef\\$"])
)""", re.VERBOSE)
_BYTE = re.compile(r"\\([0-7]{1,3}|x[0-9A-Fa-f]{1,2})")


def _byte(escape):
    return int(escape[1:], 16) if escape.startswith("x") else int(escape, 8) & 0xFF


def _decode(match):
    if match.group("simple"):
        return _SIMPLE[match.group("simple")]
    if match.group("code"):
        code = int(match.group("code"), 16)
        # NUL can't be stored, nor a surrogate: left as written.
        return chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else match.group(0)
    run = bytes(_byte(escape) for escape in _BYTE.findall(match.group(0)))
    try:
        text = run.decode("utf-8")
    except UnicodeDecodeError:
        return match.group(0)
    # PostgreSQL text can't hold NUL: left as written.
    return match.group(0) if "\x00" in text else text


def php_string_escapes(text):
    """text, a double-quoted PHP string's body, with its escapes decoded."""
    return _ESCAPE.sub(_decode, text)


if phpparse is not None and phpparse.process_php_string_escapes(r"\101\u{e9}\q") != "Aé\\q":
    phpparse.process_php_string_escapes = php_string_escapes
