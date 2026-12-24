#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Filemasks select a block's files and read their language from the path.

A mask is a path relative to the block's directory, with ``*`` (within one
directory), ``**`` (any number of directories) and ``{lang}`` (the target
language, shaped like a language code: af, pt_BR, sr@latin, zh-Hans,
b+sr+Latn).
"""

import functools
import re

from amagama.updater.languages import CODESET, normalise_language

TOKENS = re.compile(r"(\*\*/|\*\*|\*|\{lang\})")
# BCP 47 subtags are at most 8 characters; a POSIX @modifier has no limit.
# A POSIX .codeset is read in a directory's name (de_DE.UTF-8/).
LANG_PATTERN = r"[A-Za-z]{1,3}(?:[_+-][A-Za-z0-9]{1,8}|\.(?i:%s)(?=[/@])|@[A-Za-z0-9]+)*" % CODESET
# The shortest reading still takes a language of two or three letters.
SHORTEST_LANG_PATTERN = (r"[A-Za-z]{2,3}(?:[_+-][A-Za-z0-9]{1,8}|\.(?i:%s)(?=[/@])|@[A-Za-z0-9]+)*"
                         % CODESET)


def check_mask(mask, allow_lang=True):
    """Raise ValueError if mask is malformed. All compile_mask() checks:
    once they pass, compiling can't fail."""
    if not mask or mask.startswith("/") or ".." in mask.split("/"):
        raise ValueError("bad filemask %r" % mask)
    if mask.count("{lang}") > 1 or (not allow_lang and "{lang}" in mask):
        raise ValueError("bad filemask %r: {lang} at most once%s"
                         % (mask, "" if allow_lang else ", and not in exclude"))


def compile_mask(mask, allow_lang=True, greedy=False, names=()):
    """The regular expression for mask; raises ValueError if it's malformed.

    A * matches as little as it can, unless greedy, so {lang} after it takes
    as much as it can: foo_{lang} reads foo_pt_BR as pt_BR. {lang} also
    takes each of names, the keys of a block's languages table, so folders
    named chinese or portuguese_brazil can be languages (#4225).
    """
    check_mask(mask, allow_lang)
    pattern = ""
    wildcard = 0
    # Wildcards capture w0, w1, ... so a template can reuse what they matched.
    for token in TOKENS.split(mask):
        if token in ("**/", "**", "*"):
            pattern += "(?P<w%d>%s)" % (wildcard, {"**/": "(?:.*/)?", "**": ".*",
                                                    "*": "[^/]*" if greedy else "[^/]*?"}[token])
            wildcard += 1
        elif token == "{lang}":
            code = SHORTEST_LANG_PATTERN if greedy else LANG_PATTERN
            # The block's own names first, the longest first: what its table
            # names is that language, not a code read inside it.
            taken = sorted({name for name in names if name}, key=lambda name: (-len(name), name))
            pattern += "(?P<lang>%s)" % "|".join([re.escape(name) for name in taken] + [code])
        else:
            pattern += re.escape(token)
    return re.compile(pattern + r"\Z")


def wildcards(mask):
    """The wildcard tokens of mask, in order."""
    return [token for token in TOKENS.split(mask) if token in ("**/", "**", "*")]


def fill(template, match):
    """template with each wildcard replaced by what the same one in match took."""
    parts = []
    wildcard = 0
    for token in TOKENS.split(template):
        if token in ("**/", "**", "*"):
            parts.append(match.group("w%d" % wildcard))
            wildcard += 1
        else:
            parts.append(token)
    return "".join(parts)


class Selection(object):
    """The files a block imports: those matching a mask and no exclude."""

    def __init__(self, masks=None, excludes=None, names=()):
        # Checked now, compiled when first used: compiling every block's
        # masks was most of loading the sources (#4213).
        self.mask_texts = list(masks or [])
        self.exclude_texts = list(excludes or [])
        # The keys of the block's languages table, which {lang} takes too.
        self.names = tuple(names or ())
        for mask in self.mask_texts:
            check_mask(mask)
        for mask in self.exclude_texts:
            check_mask(mask, allow_lang=False)

    @functools.cached_property
    def masks(self):
        return [compile_mask(mask, names=self.names) for mask in self.mask_texts]

    @functools.cached_property
    def _shortest(self):
        return [compile_mask(mask, greedy=True, names=self.names) for mask in self.mask_texts]

    @functools.cached_property
    def excludes(self):
        return [compile_mask(mask, allow_lang=False) for mask in self.exclude_texts]

    @property
    def gives_language(self):
        return bool(self.mask_texts) and all("{lang}" in mask for mask in self.mask_texts)

    def select(self, path, lang):
        """The file's language if it's selected, else None."""
        path = path.replace("\\", "/")
        if path.endswith(".pot") or any(exclude.match(path) for exclude in self.excludes):
            return None
        if not self.masks:
            return lang
        match = self.match(path)
        return match and (match.groupdict().get("lang") or lang)

    def selects(self, path):
        """Whether the file is selected, without reading its language."""
        path = path.replace("\\", "/")
        if path.endswith(".pot") or any(exclude.match(path) for exclude in self.excludes):
            return False
        return not self.masks or any(mask.match(path) for mask in self.masks)

    def recorded(self):
        """The masks, as a fetch records them."""
        return {"files": self.mask_texts, "exclude": self.exclude_texts}

    def match(self, path):
        """The first mask's match of path, or None. Of two readings of its
        {lang}, the likelier (see likelier()): a template is filled from it."""
        path = path.replace("\\", "/")
        for mask, shortest in zip(self.masks, self._shortest):
            match = mask.match(path)
            if match:
                found = match.groupdict().get("lang")
                other = found and shortest.match(path)
                if other and likelier(found, other.group("lang")) != found:
                    return other
                return match
        return None


def likelier(longest, shortest):
    """Which of two readings of a file name's language to take, when a *
    before {lang} could end in more than one place: foo_bar_de is German
    (de) more likely than Bavarian in Germany (bar_DE), but app_pt_br is
    Brazilian Portuguese (pt_br), not Breton (br). A code that is a language
    wins; between two, one whose language has two letters; then the longest.
    """
    if not shortest or shortest == longest:
        return longest
    readings = [code for code in (longest, shortest) if normalise_language(code)]
    if len(readings) != 2:
        return readings[0] if readings else longest
    two_letters = [code for code in readings
                   if len(re.split(r"[-_@]", normalise_language(code))[0]) == 2]
    return two_letters[0] if len(two_letters) == 1 else longest
