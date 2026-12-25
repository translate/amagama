#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""TypeScript and JavaScript translation modules (#3845).

Many JavaScript projects keep a language's messages as a module exporting
an object literal, which Crowdin reads as its TypeScript or JavaScript
format::

    export const lang = {
        "Settings.General": "Allgemein",
        Language: "Sprache",
    };

The module's exported object is read as JSON would be: nested objects
flattened to dotted ids. Only literal text is read, nothing is run. Keys may
be quoted or bare; values are strings in any quotes, or backtick strings
without ${...}, or such strings joined with +; booleans, null, undefined and
numbers are left out, as untranslated. Anything else that is code (a
function call, a computed key, a template literal with ${...}, an operator)
makes the file unreadable rather than guessed at. A spread is allowed only
before the object's keys, where it gives defaults the keys override
(haruneko's ...(base() as VariantResource) of its English): it is left out.
"""

import json
import re

from translate.storage.jsonl10n import JsonFile


class Unreadable(ValueError):
    """A module that isn't an object literal of text."""


# Whitespace and comments.
_BLANK = re.compile(r"(?:\s+|//[^\n\r\u2028\u2029]*|/\*.*?\*/)+", re.DOTALL)
# What ends a line comment.
_LINE_END = re.compile(r"[\n\r\u2028\u2029]")
# Line ends as lines are counted: CRLF is one.
_LINES = re.compile(r"\r\n|[\n\r\u2028\u2029]")
_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")
# JavaScript's numbers, _ only between digits, BigInts' n too.
_DIGITS = r"\d(?:_?\d)*"
_NUMBER = re.compile(r"-?(?:0[xX][\da-fA-F](?:_?[\da-fA-F])*|0[oO][0-7](?:_?[0-7])*"
                     r"|0[bB][01](?:_?[01])*|(?:%s(?:\.(?:%s)?)?|\.%s)(?:[eE][+-]?%s)?)n?(?![\w$])"
                     % (_DIGITS, _DIGITS, _DIGITS, _DIGITS))
# After the exported object: a type it's given, and the statement's end.
_CAST = re.compile(r"\s*(?:as|satisfies)\s+[^;\n)]+")
_END = re.compile(r"[ \t]*(?:\Z|[;\n\r]|//|/\*)")
# What a value that isn't text may be: left out as untranslated.
_NOT_TEXT = ("false", "null", "undefined", "true")
# A declaration's type annotation, up to its =.
_TYPE = r"(?:\s*:\s*[^=;]+?)?\s*="

_EXPORT_DEFAULT = re.compile(r"(?:^|[;\s}])export\s+default\s+")
_MODULE_EXPORTS = re.compile(r"(?:^|[;\s}])module\.exports\s*=\s*")
_EXPORT_CONST = re.compile(r"(?:^|[;\s}])export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)" + _TYPE)

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}


# Deeper nesting than any messages file, and well inside Python's own limit.
MAX_DEPTH = 64


class _Scanner(object):

    def __init__(self, text, position=0):
        self.text = text
        self.position = position
        self.depth = 0

    def line(self):
        return len(_LINES.findall(self.text, 0, self.position)) + 1

    def fail(self, what):
        raise Unreadable("%s on line %d" % (what, self.line()))

    def skip(self):
        match = _BLANK.match(self.text, self.position)
        if match:
            self.position = match.end()

    def at(self, text):
        self.skip()
        return self.text.startswith(text, self.position)

    def take(self, text):
        if not self.at(text):
            self.fail("%r expected" % text)
        self.position += len(text)

    def word(self, pattern=_IDENTIFIER):
        self.skip()
        match = pattern.match(self.text, self.position)
        if match:
            self.position = match.end()
            return match.group()
        return None

    def string(self):
        """The text of the string literal here, its escapes read."""
        quote = self.text[self.position]
        self.position += 1
        parts = []
        while True:
            if self.position >= len(self.text):
                self.fail("unterminated string")
            char = self.text[self.position]
            self.position += 1
            if char == quote:
                return self._joined(parts)
            if char == "\\":
                parts.append(self._escape())
            elif quote == "`" and char == "$" and self.text.startswith("{", self.position):
                self.fail("a template literal with ${...}")
            elif char in "\r\n" and quote != "`":
                self.fail("a line break in a string")
            else:
                parts.append(char)

    def _joined(self, parts):
        """The text, its \\uD83D\\uDE00 surrogate pairs joined; one alone
        isn't text."""
        text = "".join(parts)
        try:
            return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
        except UnicodeDecodeError:
            self.fail("a lone surrogate")

    def _escape(self):
        text, position = self.text, self.position
        char = text[position:position + 1]
        self.position += 1
        if char in _ESCAPES:
            return _ESCAPES[char]
        if char == "\r":
            # A line continuation: nothing.
            if text.startswith("\n", self.position):
                self.position += 1
            return ""
        if char in ("\n", "\u2028", "\u2029"):
            return ""
        if char == "0" and not text[self.position:self.position + 1].isdigit():
            return "\0"
        if char == "x":
            digits = text[self.position:self.position + 2]
            self.position += 2
            return self._code(digits, 2)
        if char == "u":
            if text.startswith("{", self.position):
                end = text.find("}", self.position)
                if end < 0:
                    self.fail("a bad \\u{...} escape")
                digits = text[self.position + 1:end]
                self.position = end + 1
                return self._code(digits, None)
            digits = text[self.position:self.position + 4]
            self.position += 4
            return self._code(digits, 4)
        return char

    def _code(self, digits, length):
        if not re.fullmatch(r"[0-9A-Fa-f]{%s}" % (length or "1,6"), digits):
            self.fail("a bad escape")
        code = int(digits, 16)
        if code > 0x10FFFF:
            self.fail("a bad escape")
        return chr(code)

    def key(self):
        self.skip()
        char = self.text[self.position:self.position + 1]
        if char in ("'", '"'):
            return self.string()
        name = self.word() or self.word(_NUMBER)
        if name is None:
            self.fail("a computed or unknown key")
        return name

    def value(self):
        """The text here, a dict for an object, or None for what isn't text."""
        self.skip()
        char = self.text[self.position:self.position + 1]
        if char in ("'", '"', "`"):
            found = self.string()
            # "..." + "...": a long message split over lines.
            while self.at("+"):
                self.position += 1
                self.skip()
                if self.text[self.position:self.position + 1] not in ("'", '"', "`"):
                    self.fail("code (+ with something not a string)")
                found += self.string()
        elif char == "{":
            found = self.object()
        elif self.word(_NUMBER) is not None:
            found = None
        else:
            name = self.word()
            if name not in _NOT_TEXT:
                self.fail("code (%s)" % (name or repr(char)))
            found = None
        # A value's own "as const", or an operator: code.
        if not (self.at(",") or self.at("}")):
            self.fail("code after a value")
        return found

    def object(self):
        self.take("{")
        self.depth += 1
        if self.depth > MAX_DEPTH:
            self.fail("objects nested too deep")
        found, keyed = {}, False
        while not self.at("}"):
            if self.at("..."):
                if keyed:
                    self.fail("a spread after keys")
                self.position += 3
                self._expression()
            else:
                key = self.key()
                self.take(":")
                value = self.value()
                keyed = True
                found.pop(key, None)
                if value is not None:
                    found[key] = value
            # A value or spread ends at its , or } (value(), _expression()).
            if self.at(","):
                self.position += 1
        self.position += 1
        self.depth -= 1
        return found

    def _expression(self):
        """Skips a spread's expression, to the , or } that ends it."""
        depth = 0
        while True:
            self.skip()
            if self.position >= len(self.text):
                self.fail("an unterminated spread")
            char = self.text[self.position]
            if char in ",}" and not depth:
                return
            if char in ("'", '"', "`"):
                self.string()
                continue
            if char in "([{":
                depth += 1
            elif char in ")]}":
                depth -= 1
            self.position += 1

    def exported(self):
        """The object literal at the position, past opening parentheses,
        and nothing after it but its type and the statement's end."""
        parens = 0
        while self.at("("):
            self.position += 1
            parens += 1
        if not self.at("{"):
            self.fail("not an object literal")
        found = self.object()
        while True:
            cast = _CAST.match(self.text, self.position)
            if cast:
                self.position = cast.end()
                continue
            position = self.position
            if parens and self.at(")"):
                self.position += 1
                parens -= 1
                continue
            self.position = position
            break
        if parens or not _END.match(self.text, self.position):
            self.fail("code after the object")
        return found


def _code(text):
    """text with its comments and strings' contents blanked, lines kept: where
    to look for its exports."""
    parts, start, i, n = [], 0, 0, len(text)
    while i < n:
        if text.startswith("//", i):
            line_end = _LINE_END.search(text, i)
            end = line_end.start() if line_end else n
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
        elif text[i] in "'\"`":
            end = i + 1
            while end < n and text[end] != text[i]:
                end += 2 if text[end] == "\\" else 1
            end = min(end + 1, n)
        else:
            i += 1
            continue
        parts += [text[start:i], re.sub(r"[^\n\r]", " ", text[i:end])]
        start = i = end
    parts.append(text[start:])
    return "".join(parts)


def _declared(text, name):
    match = re.search(r"(?:^|[;\s}])(?:const|let|var)\s+%s" % re.escape(name) + _TYPE,
                      _code(text))
    if not match:
        raise Unreadable("no declaration of %s" % name)
    return match.end()


def module_object(text):
    """The dict a translation module exports, or Unreadable."""
    text = text.lstrip("\ufeff")
    code = _code(text)
    match = _EXPORT_DEFAULT.search(code) or _MODULE_EXPORTS.search(code)
    if match:
        scanner = _Scanner(text, match.end())
        name = scanner.word()
        if name is not None:
            # export default messages; with const messages = {...} before.
            scanner = _Scanner(text, _declared(text, name))
        return scanner.exported()
    found = list(_EXPORT_CONST.finditer(code))
    if len(found) != 1:
        raise Unreadable("no exported object" if not found else "more than one export")
    return _Scanner(text, found[0].end()).exported()


def is_module(text):
    """Whether text is a translation module this reads."""
    try:
        module_object(text)
    except Unreadable:
        return False
    return True


class JSModuleFile(JsonFile):
    """A translation module, read as the JSON its object would be."""

    def parse(self, data):
        if hasattr(data, "read"):
            data = data.read()
        if isinstance(data, bytes):
            data = data.decode("utf-8")
        # ASCII: the JSON reader guesses at other bytes' encoding, and logs it.
        super().parse(json.dumps(module_object(data)).encode("ascii"))
