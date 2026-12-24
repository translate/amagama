#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Sources-file blocks for repositories, from the localisation configuration
they commit, for review.

Each kind of configuration has a resolver, which reads a repository and gives
its blocks' file settings; this names the blocks, checks them and counts what's
left out.
"""

import collections
import contextlib
import contextvars
import posixpath
import re
import urllib.parse

from amagama.updater.fetchers import FetchError, run_tool
from amagama.updater.filemask import compile_mask
from amagama.updater.formats import keyed_template
from amagama.licences import UNREAD, Inferred, later_of, or_later
from amagama.updater.generate import (Names, Pacer, check_block, clone, declared_licences, identity,
                                      matches, matching, normal_url, with_mirror)
from amagama.updater.languages import normalise_language
from amagama.updater.sources import sparse_patterns

# Copies of other projects' trees.
VENDORED = re.compile(r"(?:^|/)(?:vendor|node_modules|wp-content|subprojects|third_party)/")
# Tests' own configurations, of made-up projects.
TESTS = re.compile(r"(?:^|/)(?:tests?|__tests__|testdata|fixtures?)/")
# amaGama's format of a file, by its extension ("po" for none).
EXTENSIONS = {
    ".po": "po",
    ".pot": "po",
    ".ts": "ts",
    ".xliff": "xliff",
    ".xlf": "xliff",
    ".json": "json",
    ".properties": "properties",
    ".php": "php",
    ".ftl": "fluent",
    ".dtd": "dtd",
    ".strings": "strings",
    ".arb": "arb",
    ".resx": "resx",
}


def format_of(path):
    """amaGama's format for a file by its name, or None if amaGama doesn't read it."""
    extension = posixpath.splitext(path)[1].lower()
    if extension == ".xml" and re.search(r"(?:^|/)composeResources/values[^/]*/[^/]+\.xml\Z", path):
        return "compose"
    if extension == ".xml" and re.search(r"(?:^|/)values[^/]*/[^/]+\.xml\Z", path):
        return "android"
    if re.search(r"(?:^|/)_locales/[^/]+/messages\.json\Z", path):
        return "webextension"
    return EXTENSIONS.get(extension)


def is_english(code):
    lang = normalise_language(code) if code else None
    return bool(lang) and re.split(r"[_@]", lang)[0] == "en"


def join(directory, path):
    """A configuration's path, relative to its directory, as relative to the
    repository; None if it leads outside."""
    path = re.sub(r"/+", "/", str(path).strip().replace("\\", "/"))
    while path.startswith("./"):
        path = path[2:]
    joined = posixpath.normpath(posixpath.join(directory, path.lstrip("/")))
    if joined == ".":
        return ""
    return None if joined.startswith("../") or joined == ".." else joined


def slug(text):
    """text as part of a block's name."""
    return re.sub(r"[^\w.-]+", "-", text).strip("-")


# The repositories blocks() couldn't read, while unread_repositories() is in
# effect.
_UNREAD = contextvars.ContextVar("unread", default=None)


@contextlib.contextmanager
def unread_repositories():
    """Collect, in the set given, the normal_url()s of the repositories
    blocks() couldn't read (a timeout, a server error), so their blocks can
    be kept as they were rather than dropped as gone."""
    token = _UNREAD.set(set())
    try:
        yield _UNREAD.get()
    finally:
        _UNREAD.reset(token)


def blocks(repositories, prefix, resolve, what, covered=(), names=None, pause=None, licences=None,
           mirrors=None):
    """(blocks, skipped) for repositories, as resolve reads them.

    resolve(url) gives None if the repository isn't there, else (candidates,
    skipped): a candidate is a block's file settings with a "suffix" for its
    name (None for the repository's name alone), and skipped counts what the
    resolver left out, {(kind, reason): count}. Blocks are dicts of
    sources-file settings; skipped adds repositories and the candidates (what)
    left out here. covered are repositories other blocks already import;
    names is the generate.Names the blocks take theirs from; licences maps
    normal_url() to a repository's SPDX licence, a licences.Inferred one
    marking its blocks licence_inferred. mirrors maps a repository
    to a copy of it for resolve to read; the block is the repository's, and
    fetches from the copy if the repository is on a community host. Reads
    are spaced as Pacer.of(pause).
    """
    covered = {normal_url(url) for url in covered}
    licences = licences or {}
    names = names or Names()
    found, skipped = [], collections.Counter()
    pacer = Pacer.of(pause)
    for url in repositories:
        if {normal_url(url), normal_url((mirrors or {}).get(url, url))} & covered:
            skipped["repositories", "imported by another block"] += 1
            continue
        read_url = (mirrors or {}).get(url, url)
        pacer.wait(read_url)
        detected = licences.get(normal_url(url))
        # A GPL-family licence GitHub detects is -only; the project's own
        # files may say "or later", read while it's cloned.
        try:
            with declared_licences([read_url] if later_of(detected) else []) as declared:
                resolved = resolve(read_url)
        except FetchError:
            skipped["repositories", "not read"] += 1
            if _UNREAD.get() is not None:
                _UNREAD.get().add(normal_url(url))
            continue
        if resolved is None:
            skipped["repositories", "not found"] += 1
            continue
        candidates, reasons = resolved
        skipped.update(reasons)
        licence = or_later(detected, declared.get(normal_url(read_url)) or [])
        owner_repo = urllib.parse.urlsplit(url).path.strip("/").removesuffix(".git")
        title = owner_repo.rsplit("/", 1)[-1]
        base = "%s-%s" % (prefix, slug(title))
        if base in names:
            base = "%s-%s" % (prefix, slug(owner_repo))

        def identity_of(settings, licence=licence):
            return identity(url, None, settings.get("template"), settings.get("segment", False),
                            licence)
        identities = collections.Counter(identity_of(candidate) for candidate in candidates)
        # Names in two passes, valid blocks only: those kept first, so a new
        # block read before one generated before can't take its name (#4199).
        made = []
        for candidate in candidates:
            settings = {key: value for key, value in candidate.items() if key != "suffix"}
            block = with_mirror(dict({"name": None, "title": title, "source": "git", "url": url},
                                     **settings), (mirrors or {}).get(url), exists=lambda url: False)
            if licence:
                block["licence"] = licence
                if isinstance(detected, Inferred):
                    block["licence_inferred"] = True
            # A previous name is kept for the same files, or when nothing
            # else here reads the same.
            # As recorded before, too: under GitHub's -only, or its -or-later,
            # or without a licence, before one was looked up (#4110).
            kept = next((name for name in (
                names.kept(identity_of(settings, recorded), settings.get("files", ())) or (
                    names.kept(identity_of(settings, recorded))
                    if identities[identity_of(settings)] == 1 else None)
                for recorded in dict.fromkeys((licence, detected, later_of(detected), None)))
                if name), None)
            new = "%s-%s" % (base, slug(candidate["suffix"])) if candidate.get("suffix") else base
            block["name"] = kept or new
            try:
                check_block(block)
            except ValueError as e:
                skipped[what, "not a valid block: %s" % str(e).split(": ", 1)[-1]] += 1
                continue
            made.append((block, kept, new))
        for block, kept, _ in made:
            if kept:
                names.take(kept)
        for block, kept, new in made:
            unique = kept or names.unique(new)
            block["name"] = unique
            if detected is UNREAD:
                # For generate.with_hand_licences(), which takes it out.
                block["licence_unread"] = True
            names.take(unique)
            found.append(block)
    return found, dict(skipped)


def read_file(directory, path):
    """A file's text in a clone made without a checkout."""
    return run_tool("git", "-C", directory, "show", "HEAD:" + path, trusted=directory)


def configs(paths, configuration):
    """The paths configuration (a compiled pattern) matches, but vendored
    copies and tests'."""
    return [path for path in paths if configuration.search(path)
            and not VENDORED.search(path) and not TESTS.search(path)]


def read(url, configuration):
    """(paths, {configs() path: text}) of url's default branch, or None if
    the repository isn't there. A config that can't be read (its contents
    are fetched as it's read) raises FetchError, as a failed clone does."""
    with clone(url, None) as cloned:
        if cloned is None:
            return None
        directory, paths = cloned
        return paths, {path: read_file(directory, path) for path in configs(paths, configuration)}


def first_text(directory, pattern, paths):
    """The text of the first of paths, in a clone at directory, that pattern
    (a file mask without {lang}) matches, or None."""
    try:
        mask = compile_mask(pattern, allow_lang=False)
    except ValueError:
        return None
    path = next((path for path in paths if mask.match(path)), None)
    if path is None:
        return None
    try:
        return read_file(directory, path)
    except (FetchError, UnicodeError):
        return None


def po_format(directory, pattern, paths):
    """"po-mono" for an English PO file keyed by id, the first pattern
    matches in a clone; None for ordinary PO, or a file that can't be read."""
    text = first_text(directory, pattern, paths)
    try:
        return "po-mono" if text is not None and keyed_template(
            pattern, text.encode("utf-8")) else None
    except Exception:
        # What Translate Toolkit can't parse is left to import as before.
        return None


def candidates(files, paths, what, nothing):
    """(candidates, skipped) for repositories.blocks() from the files a
    repository's configurations give, and its paths.

    Each file is a dict: its translations (mask), amaGama format ("po" for
    none), template (a monolingual source), source (a bilingual one, which
    the mask mustn't take for a translation), language overrides and name,
    and optionally excludes: masks of files the configuration leaves out.
    Files of one format and language overrides share a block, but a
    monolingual file has its own, for its template, named by the file. A
    mask matching no file is dropped; skipped counts the groups left, as
    (what, nothing).
    """
    groups, skipped = {}, collections.Counter()
    for found in files:
        key = (found["format"], found["template"] or "", tuple(sorted(found["languages"].items())))
        group = groups.setdefault(key, dict(found, masks=set(), sources=set(), excluded=set()))
        group["excluded"].update(found.get("excludes") or ())
        group["masks"].add(found["mask"])
        if found["source"]:
            group["sources"].add(found["source"])
    found_candidates = []
    # The repository's shared block first, then a block per template.
    for (file_format, template, languages), group in sorted(
            groups.items(), key=lambda item: (bool(item[0][1]), item[0])):
        template = template or None
        # The configuration's language overrides name languages too.
        names = [name for name, _ in languages]
        found_masks = matching(group["masks"], paths, template, group["sources"], names)
        if not found_masks:
            skipped[what, nothing] += 1
            continue
        candidate = {"suffix": group["name"] if template else None, "files": found_masks}
        # A source file a mask also matches isn't a translation.
        exclude = sorted({source for source in group["sources"]
                          if any(matches(mask, source, names) for mask in found_masks)}
                         | group["excluded"])
        if exclude:
            candidate["exclude"] = exclude
        candidate["sparse"] = sparse_patterns(found_masks, template)
        if file_format != "po":
            candidate["format"] = file_format
        if template:
            candidate["template"] = template
        if languages:
            candidate["languages"] = dict(languages)
        found_candidates.append(candidate)
    return found_candidates, skipped
