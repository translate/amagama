#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""TypeScript and JavaScript translation modules (#3845)."""

import io

import pytest

from amagama.updater import formats
from amagama.updater.jsmodule import JSModuleFile, Unreadable, is_module, module_object


@pytest.mark.parametrize("text", [
    "export default {save: 'Stoor'};",
    "export const lang = {\n    save: 'Stoor',\n};\n",
    "module.exports = {save: 'Stoor'}",
    # A declaration exported by name, with a type and "as const".
    "import type { Messages } from './en';\n"
    "const messages: Messages = ({save: 'Stoor'} as const);\nexport default messages;\n",
    "const en = ({\n  save: 'Stoor'\n} as const);\nexport default en;",
    "\ufeff/* Generated */\nexport default {\n  // Buttons\n  save: 'Stoor', // short\n}\n",
    # The export, not a comment or string about one.
    "// export default {other: 'x'}\n/* module.exports = {} */\n"
    "const note = 'export default {}';\nexport const lang = {save: 'Stoor'};",
    "export default ({save: 'Stoor'}) as Messages;\nexport function t() {}",
    "export default {save: 'Stoor'} satisfies Messages // checked",
    "const en = (\n  {save: 'Stoor'}\n  as const\n);\nexport default en;",
])
def test_exports(text):
    assert module_object(text) == {"save": "Stoor"}
    assert is_module(text)


def test_values():
    text = r"""export default {
  "quoted.key": "Dubbel",
  'single': 'Enkel',
  bare_$key: `Agter`,
  42: "Getal",
  joined: "Een " +
    'twee ' + `drie`,
  escapes: "a\nb\t\u00e9\u{1F600}\x41\'\"\\",
  pair: "\uD83D\uDE00",
  continued: "een \
twee", nul: "a\0",
  nested: { deeper: { title: "Opskrif" }, empty: {} },
  untranslated: false, missing: null, gone: undefined, count: 3, ratio: -1.5e3, flag: true,
  hex: 0x1F, octal: 0o17, binary: 0b1_01, big: 10n, grouped: 1_000.5, small: .5e-3,
  "": "Niks",
};"""
    assert module_object(text) == {
        "quoted.key": "Dubbel", "single": "Enkel", "bare_$key": "Agter", "42": "Getal",
        "joined": "Een twee drie", "escapes": "a\nb\té\U0001F600A'\"\\",
        "pair": "\U0001F600", "continued": "een twee", "nul": "a\0",
        "nested": {"deeper": {"title": "Opskrif"}, "empty": {}},
        "": "Niks"}


def test_cr_line_ends():
    """Old Mac line ends end a line comment too."""
    assert module_object("// Messages\rexport default {\r  save: 'Stoor', // short\r}\r") == {
        "save": "Stoor"}


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r", "\u2028"])
def test_error_line(end):
    """An unreadable file's error gives the line, whatever its line ends."""
    text = end.join(["export default {", "  save: 'Stoor',", "  open: t('Oop'),", "};"])
    with pytest.raises(Unreadable, match="on line 3$"):
        module_object(text)


def test_crlf_continuation():
    assert module_object('export default {a: "een \\\r\ntwee"}') == {"a": "een twee"}


def test_later_key_wins():
    assert module_object("export default {a: 'x', b: 'y', a: 'z'}") == {"b": "y", "a": "z"}
    # A later untranslated value leaves the key untranslated.
    assert module_object("export default {a: 'x', a: false}") == {}


def test_spread_before_keys():
    """A spread of defaults before the keys is left out (haruneko's English)."""
    text = ("import enUS from './en_US';\nfunction base() { return enUS; }\n"
            "const translations: VariantResource = {\n"
            "  ...(base() as VariantResource),\n  save: 'Stoor',\n};\n"
            "export default translations;\n")
    assert module_object(text) == {"save": "Stoor"}
    assert module_object("export default {...{a: '}', b: [1, 2]}, ...more, c: 'x'}") == {"c": "x"}


@pytest.mark.parametrize("text", [
    "",
    "import type { Messages } from './en';\n",
    "export function t(key) { return key; }",
    "export default function () { return {}; }",
    "export default [\"Stoor\"];",
    "export const a = {x: 'y'};\nexport const b = {x: 'z'};",
    "const other = {save: 'Stoor'};\nexport default messages;",
    "export default {save: t('Stoor')};",
    "export default {save: `Stoor ${name}`};",
    "export default {[key]: 'Stoor'};",
    "export default {save: 'Stoor' + name};",
    "export default {save: 'Stoor'} + call();",
    "export default ({save: 'Stoor'}).save;",
    "export default ({save: 'Stoor'};",
    "// export default {save: 'Stoor'}\n",
    "const x = 'export default {save: \"Stoor\"}';",
    "export default {count: 1__0};",
    "export default {count: 1_};",
    "export default {count: 0x};",
    "export default {save: 'Stoor\r'}",
    "export default {save: 'Stoor'.toUpperCase()};",
    "export default {save: 'Stoor' as const};",
    "export default {save: ['Stoor']};",
    "export default {save() { return 'Stoor'; }};",
    "export default {save: 'Stoor', ...more};",
    "export default {save: 'Stoor'",
    "export default {save: 'Stoor\n'}",
    "export default {save: 'Stoor\\x4'}",
    "export default {save: 'Stoor\\u{110000}'}",
    "export default {save: 'Stoor\\uD83D'}",
    "export default {save: 'Stoor\\u{41",
    "export default {save: `Stoor",
    "export default {...more",
    "export default {save 'Stoor'}",
    "export default {a: 'x' b: 'y'}",
    "export default " + "{a: " * 100 + "'x'" + "}" * 100,
])
def test_code_is_unreadable(text):
    """What is code is refused, not guessed at, and nothing is run."""
    with pytest.raises(Unreadable):
        module_object(text)
    assert not is_module(text)


def test_reader(tmp_path):
    """Read as JSON would be: nested keys as dotted ids."""
    path = tmp_path / "de.ts"
    path.write_text("export const lang = {\n  save: 'Speichern',\n  menu: {open: 'Öffnen'},\n"
                    "  later: false,\n};\n", encoding="utf-8")
    store = formats.open_store(str(path), "js-module")
    assert [(unit.getid(), unit.source) for unit in store.units] == [
        (".save", "Speichern"), (".menu.open", "Öffnen")]
    assert formats.is_monolingual("js-module")
    for data in ("export default {a: 'b'}", io.BytesIO(b"export default {a: 'b'}")):
        store = JSModuleFile()
        store.parse(data)
        assert [unit.source for unit in store.units] == ["b"]
    path.write_text("export default {save: t('x')};", encoding="utf-8")
    with pytest.raises(Unreadable, match="code"):
        formats.open_store(str(path), "js-module")
