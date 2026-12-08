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

Translate Toolkit 3.21 rejects a whole file for one value that isn't quoted
text: a computed one (''.(int) config('x', 16).'') or another entry's
($_lang['b']). Earlier versions skipped such an entry and read the rest
(#3978); so does this, by leaving it out of the tree its reader walks.
"""

import re

try:
    from phply import phpparse
    from phply.phpast import (Array, ArrayElement, Assignment, BinaryOp, Constant, FunctionCall,
                              Return, UnaryOp, Variable)
    from translate.storage import php
except ImportError:
    # PHP is an optional reader (Translate Toolkit's php extra): without
    # phply there's nothing to patch.
    phpparse = php = None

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


def _text(value):
    """(whether value is quoted text, joined with simple variables, as
    Translate Toolkit reads it; whether it has any text)."""
    if isinstance(value, str):
        return True, True
    if isinstance(value, Variable):
        name = value.name
        simple = getattr(php, "_simple_php_variable_end", None)
        return isinstance(name, str) and (simple is None or simple(name, 0) == len(name)), False
    if isinstance(value, BinaryOp) and value.op == ".":
        left, left_text = _text(value.left)
        right, right_text = _text(value.right)
        return left and right, left_text or right_text
    return False, False


def _readable(value):
    """Whether Translate Toolkit reads value: text, an array (its entries
    are each judged), or a literal number, true, false or null it skips."""
    if isinstance(value, Array) or isinstance(value, (int, float)):
        return True
    if isinstance(value, UnaryOp) and value.op in ("+", "-") and isinstance(value.expr, (int, float)):
        return True
    if isinstance(value, Constant) and str(value.name).lower() in ("true", "false", "null"):
        return True
    text, has_text = _text(value)
    return text and has_text


def _keep_readable(array):
    """array with the entries Translate Toolkit can't read left out, nested
    arrays included."""
    kept = []
    for item in array.nodes:
        if isinstance(item, ArrayElement) and isinstance(item.value, Array):
            _keep_readable(item.value)
        elif isinstance(item, ArrayElement) and not _readable(item.value):
            continue
        kept.append(item)
    array.nodes = kept
    return array


def readable_tree(tree):
    """The statements of a parsed PHP file whose values Translate Toolkit
    reads, unreadable entries left out (#3978)."""
    kept = []
    for item in tree:
        if isinstance(item, Assignment) and isinstance(item.expr, Array):
            _keep_readable(item.expr)
        elif isinstance(item, Assignment) and not _readable(item.expr):
            continue
        elif isinstance(item, Return) and isinstance(item.node, Array):
            _keep_readable(item.node)
        elif isinstance(item, FunctionCall) and item.name == "define" and len(item.params) > 1 \
                and not _readable(item.params[1].node):
            continue
        kept.append(item)
    return kept


class _ReadableParser(object):
    """A phply parser whose trees hold only what Translate Toolkit reads."""

    def __init__(self, parser):
        self._parser = parser

    def __getattr__(self, name):
        return getattr(self._parser, name)

    def parse(self, *args, **kwargs):
        return readable_tree(self._parser.parse(*args, **kwargs))


def _units(source):
    """The units Translate Toolkit reads in a PHP file's source, or None if
    it rejects the file (or fails on it: a probe mustn't stop the import)."""
    try:
        store = php.phpfile()
        store.parse(source)
    except Exception:
        return None
    return [(unit.getid(), unit.source) for unit in store.units]


# Both kinds of value Translate Toolkit 3.21 rejects a file for, in one file:
# each read builds a parser, which is slow where phply can't save its tables.
_PROBE = (b"<?php\n$_lang['a'] = $_lang['b'];\n$_lang['b'] = 'B';\n"
          b"return ['age' => ''.(int) f('x', 16).'', 'd' => 'D'];\n")
_PROBE_UNITS = [("$_lang['b']", "B"), ("return[]->'d'", "D")]

if php is not None and hasattr(php, "make_parser") and _units(_PROBE) is None:
    _make_parser = php.make_parser
    php.make_parser = lambda *args, **kwargs: _ReadableParser(_make_parser(*args, **kwargs))
    if _units(_PROBE) != _PROBE_UNITS:
        # Not the reader this was written for: left as it is.
        php.make_parser = _make_parser
