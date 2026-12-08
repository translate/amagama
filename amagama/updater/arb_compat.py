#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Read an ARB file whose untranslated keys are null, as Crowdin writes
them; applied only while Translate Toolkit's reader needs it.

Translate Toolkit rejects a whole ARB file for one key that isn't text:
"Key 's_required' does not contain string: None" (#3980). A null key is
untranslated, so it's left out, with its @key metadata, and the rest read.
"""

from translate.storage import base, jsonl10n


def _without_nulls(extract_units):
    """ARBJsonFile._extract_units, leaving out the keys whose value is null."""
    def extract(self, data, *args, **kwargs):
        if isinstance(data, dict):
            nulls = {key for key, value in data.items() if not key.startswith("@") and value is None}
            if nulls:
                data = {key: value for key, value in data.items()
                        if key not in nulls and key.removeprefix("@") not in nulls}
        return extract_units(self, data, *args, **kwargs)
    return extract


def _units(source):
    """The (id, text) of an ARB file's units, or None if it's rejected."""
    try:
        store = jsonl10n.ARBJsonFile()
        store.parse(source)
    except base.ParseError:
        return None
    return [(unit.getid(), unit.source) for unit in store.units if unit.getid() != "@"]


_PROBE = b'{"@@locale": "sv", "a": null, "@a": {"description": "A"}, "b": "B"}'

if _units(_PROBE) is None:
    _extract_units = jsonl10n.ARBJsonFile._extract_units
    jsonl10n.ARBJsonFile._extract_units = _without_nulls(_extract_units)
    if _units(_PROBE) != [("b", "B")]:
        # Not the reader this was written for: left as it is.
        jsonl10n.ARBJsonFile._extract_units = _extract_units
