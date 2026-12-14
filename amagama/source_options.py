#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Which sources a lookup's suggestions may come from, and how much each counts."""

from fnmatch import fnmatchcase
import functools
import math

from license_expression import ExpressionError, LicenseSymbol, LicenseWithExceptionSymbol, Licensing

MAX_WEIGHT = 10
# The blocks a suggestion lists, unless the client asks for all (#3910): a
# common translation can come from hundreds.
LISTED_SOURCES = 10
LICENSING = Licensing()
# What license-expression raises for a malformed expression: its own error, and
# these for some ("()", ",", "(and +").
MALFORMED = (ExpressionError, AttributeError, IndexError, AssertionError)


def _matches(name, globs):
    return any(fnmatchcase(name, glob) for glob in globs)


@functools.lru_cache(maxsize=1024)
def licence_allowed(expression, allowed):
    """Whether the SPDX expression can be met with only the allowed licences.

    allowed is globs, those starting with ! leaving licences out; with only
    those, every other licence is allowed. SPDX identifiers ignore case. An
    exception only adds permissions, so WITH needs just its licence.
    """
    globs = [glob.lower() for glob in allowed]
    excluded = [glob[1:] for glob in globs if glob.startswith('!')]
    included = [glob for glob in globs if not glob.startswith('!')] or ['*']

    def met(node):
        if isinstance(node, LicenseWithExceptionSymbol):
            node = node.license_symbol
        if isinstance(node, LicenseSymbol):
            key = node.key.lower()
            return _matches(key, included) and not _matches(key, excluded)
        if isinstance(node, LICENSING.OR):
            return any(met(arg) for arg in node.args)
        return all(met(arg) for arg in node.args)
    if not expression:
        return False
    try:
        parsed = LICENSING.parse(expression)
    except MALFORMED:
        return False
    # None for a blank expression.
    return parsed is not None and met(parsed)


# ?licence_inferred='s values: whether sources with an inferred licence count.
BOOLEANS = {"true": True, "yes": True, "1": True, "false": False, "no": False, "0": False}


class SourceOptions(object):
    """Block-name globs to exclude or keep only, (glob, weight) pairs, licence
    globs, globs of check names a suggestion mustn't be flagged with, and
    whether sources whose licence was inferred count (#4053)."""

    def __init__(self, exclude=(), only=(), weights=(), licences=(), exclude_checks=(),
                 licence_inferred=True):
        self.exclude = list(exclude)
        self.only = list(only)
        self.weights = list(weights)
        self.licences = tuple(licences)
        self.exclude_checks = list(exclude_checks)
        self.licence_inferred = licence_inferred

    @classmethod
    def from_args(cls, args):
        """From ?exclude=, ?only=, ?weight=, ?licence=, ?exclude_checks= and
        ?licence_inferred=; ValueError for a bad weight or
        licence_inferred."""
        def items(name):
            return [item.strip() for item in args.get(name, '').split(',') if item.strip()]

        weights = []
        for item in items('weight'):
            glob, colon, value = item.rpartition(':')
            weight = float(value) if colon and glob else math.nan
            if not 0 <= weight <= MAX_WEIGHT:
                raise ValueError("weight must be glob:number from 0 to %d, not %s"
                                 % (MAX_WEIGHT, item))
            weights.append((glob, weight))
        inferred = args.get('licence_inferred', '').strip().lower() or 'true'
        if inferred not in BOOLEANS:
            raise ValueError("licence_inferred must be true or false, not %s" % inferred)
        return cls(items('exclude'), items('only'), weights, items('licence'),
                   items('exclude_checks'), BOOLEANS[inferred])

    def __bool__(self):
        return bool(self.exclude or self.only or self.weights or self.licences
                    or self.exclude_checks or not self.licence_inferred)

    def kept(self, names, licences=None, inferred=None):
        """The names a suggestion keeps, or None if it is left out.

        licences gives each block's licence, for the licence globs; inferred
        the blocks whose licence was inferred, left out unless
        licence_inferred. A suggestion stays while any of its sources does;
        one with no recorded source is left out only by only or licence globs.
        """
        licences = licences or {}
        inferred = () if self.licence_inferred else inferred or ()
        kept = [name for name in names
                if (not self.only or _matches(name, self.only))
                and not _matches(name, self.exclude)
                and name not in inferred
                and (not self.licences or licence_allowed(licences.get(name), self.licences))]
        if not kept and (names or self.only or self.licences):
            return None
        return kept

    def name_weight(self, name, defaults=None):
        """name's weight: its first matching glob's, else its default, else 1."""
        return next((weight for glob, weight in self.weights if fnmatchcase(name, glob)),
                    (defaults or {}).get(name, 1.0))

    def weight(self, names, defaults=None):
        """The best weight of names."""
        return max((self.name_weight(name, defaults) for name in names), default=1.0)

    def listed(self, names, defaults=None, limit=None):
        """names, the most telling first (by weight, then by name): at most
        limit of them (None: all), besides any a weight glob matches, which a
        client weighing suggestions by them needs (#3910)."""
        names = sorted(names, key=lambda name: (-self.name_weight(name, defaults), name))
        if limit is None or len(names) <= limit:
            return names
        globs = [glob for glob, weight in self.weights]
        weighted = [name for name in names if _matches(name, globs)]
        others = [name for name in names if not _matches(name, globs)]
        kept = set(weighted) | set(others[:max(limit - len(weighted), 0)])
        return [name for name in names if name in kept]

    def choose(self, results, max_candidates, defaults=None, licences=None, max_sources=None,
               inferred=None):
        """The results kept, at most max_candidates: best quality times weight
        first, then the one more sources supplied, then in the given order.
        A result flagged with a check exclude_checks matches is left out, and
        sources are kept as kept() keeps them.
        Each lists its sources by listed() (at most max_sources; None: all),
        with how many there are in sources_count."""
        chosen = []
        for result in results:
            if any(_matches(name, self.exclude_checks) for name in result.get('checks', ())):
                continue
            kept = self.kept(result['sources'], licences, inferred)
            if kept is not None:
                chosen.append(dict(result, sources=kept))
        chosen.sort(key=lambda result: (
            result['quality'] * self.weight(result['sources'], defaults), len(result['sources'])),
            reverse=True)
        chosen = chosen[:max_candidates]
        for result in chosen:
            result['sources_count'] = len(result['sources'])
            result['sources'] = self.listed(result['sources'], defaults, max_sources)
        return chosen
