#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""Read Android string resources as Android does, where Translate Toolkit's
reader doesn't; each fix applies only while Translate Toolkit needs it.

Android collapses runs of whitespace in a string and trims its ends, but
only ASCII whitespace (aapt2 tests each byte with isspace()): a no-break
space (U+00A0), a narrow one (U+202F) or a thin space stay, at the ends too.
Translate Toolkit collapses with \\s and trims with str.strip(), which take
them too (#3916). While its reader works, each such space stands in as a
character of the Supplementary Private Use Area, which no collapsing or
trimming takes, and is put back in the text it reads.

Compose Multiplatform's resources look like Android's, but its build reads
a string's text taking only \\uXXXX, \\n, \\t and \\\\ as escapes, quotes and
whitespace as they are (handleSpecialCharacters). Translate Toolkit reads
them by Android's rules, dropping quotes and collapsing and trimming
whitespace (#3917).
"""

import contextvars
import re

from lxml import etree
from translate.storage import aresource

# Unicode's whitespace past ASCII, and the stand-in for each.
_KEPT = [chr(code) for code in range(0x80, 0x10000) if chr(code).isspace()]
_HOLD = str.maketrans({space: chr(0xF0000 + ord(space)) for space in _KEPT})
_PUT_BACK = str.maketrans({chr(0xF0000 + ord(space)): space for space in _KEPT})
_STAND_IN = re.compile("[%s]" % "".join(chr(0xF0000 + ord(space)) for space in _KEPT))
# Whether the string being read holds its spaces: not one that has a stand-in
# of its own (a Supplementary Private Use character, as some icon fonts use).
_holding = contextvars.ContextVar("holding", default=True)

_process_string = aresource.DecodingXMLParser.process_string
_get_xml_text_value = aresource.AndroidResourceUnit.get_xml_text_value


def _held_process_string(self, content):
    if not _holding.get():
        return _process_string(self, content)
    text, trim_start, trim_end = _process_string(self, content.translate(_HOLD))
    # Escaped spaces (\u00A0) are decoded in there: held too, as the ends
    # are trimmed after.
    return text.translate(_HOLD), trim_start, trim_end


# Compose's escapes, read left to right, so an escaped backslash masks what
# follows it ("\\\\u00e9" is "\\u00e9").
_COMPOSE_ESCAPE = re.compile(r"\\(?:u([0-9a-fA-F]{4})|(.))", re.DOTALL)
_COMPOSE_CHARACTER = {"n": "\n", "t": "\t", "\\": "\\"}


def _compose_escape(match):
    if match[1]:
        return chr(int(match[1], 16))
    return _COMPOSE_CHARACTER.get(match[2], match[0])


def _compose_string(self, content):
    """A Compose string's text: its escapes decoded, nothing else changed."""
    return _COMPOSE_ESCAPE.sub(_compose_escape, content), False, False


def _android_or_compose(android):
    def process_string(self, content):
        if not self.escape_all:
            return _compose_string(self, content)
        return android(self, content)
    return process_string


def _put_back_text_value(self, xmltarget):
    if _STAND_IN.search(etree.tostring(xmltarget, encoding="unicode", with_tail=False)):
        held = _holding.set(False)
        try:
            return _get_xml_text_value(self, xmltarget)
        finally:
            _holding.reset(held)
    return _get_xml_text_value(self, xmltarget).translate(_PUT_BACK)


def _collapses_no_break_spaces():
    store = aresource.AndroidResourceFile()
    store.parse(b'<resources><string name="a">\xc2\xa0a\xc2\xa0\xc2\xa0b\xc2\xa0</string>'
                b'</resources>')
    return store.units[0].source != "\u00a0a\u00a0\u00a0b\u00a0"


def _reads_compose_as_android():
    store = aresource.CMPResourceFile()
    store.parse(b'<resources><string name="a">"Quoted"  text</string></resources>')
    return store.units[0].source != '"Quoted"  text'


_android = _process_string
if _collapses_no_break_spaces():
    _android = _held_process_string
    aresource.AndroidResourceUnit.get_xml_text_value = _put_back_text_value
if _reads_compose_as_android():
    aresource.DecodingXMLParser.process_string = _android_or_compose(_android)
elif _android is not _process_string:
    aresource.DecodingXMLParser.process_string = _android
