#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""What the commands writing sources-file blocks share: naming, checking
blocks against their repositories, and writing them for review."""

import collections
import contextlib
import contextvars
import json
import os
import random
import re
import shutil
import tempfile
import time
import tomllib
import urllib.parse

from amagama.licences import UNREAD, Inferred, later_of, normalise_licence, or_later
from amagama.updater.fetchers import FetchError, Git, run_tool
from amagama.updater.filemask import Selection, compile_mask, fill
from amagama.updater.formats import is_monolingual, open_store
from amagama.updater.pairing import text
from amagama.updater.sources import Block, _expand, sparse_patterns


# Hosts run by and for a community project, whose load a mirror takes off:
# a block from one fetches from its mirror (see Block.fingerprint).
COMMUNITY_HOSTS = {
    "codeberg.org", "git.savannah.gnu.org", "git.savannah.nongnu.org", "git.sv.gnu.org",
    "gitlab.freedesktop.org", "gitlab.gnome.org", "gitlab.xfce.org", "invent.kde.org",
    "salsa.debian.org",
}
# Projects' own mirrors of their repositories: (pattern of the repository,
# the mirror with the pattern's group).
KNOWN_MIRRORS = [
    (r"https://gitlab\.gnome\.org/GNOME/([\w.-]+?)(?:\.git)?/?", "https://github.com/GNOME/{0}"),
    (r"https://invent\.kde\.org/[\w.-]+/([\w.-]+?)(?:\.git)?/?", "https://github.com/KDE/{0}"),
    (r"https://gitlab\.xfce\.org/[\w.-]+/([\w.-]+?)(?:\.git)?/?",
     "https://github.com/xfce-mirror/{0}"),
]


# Seconds between a generator's requests to one host: a random pause between these.
PAUSE = (2, 6)


class Pacer(object):
    """Spaces requests to each host by a random pause between low and high
    seconds; a request to another host needn't wait."""

    def __init__(self, low=PAUSE[0], high=PAUSE[1]):
        self.low, self.high = low, high
        self.due = {}

    @classmethod
    def of(cls, pause):
        """A Pacer: pause seconds (0 doesn't wait), or None for PAUSE's."""
        return cls() if pause is None else cls(pause, pause)

    def wait(self, url):
        host = urllib.parse.urlsplit(url).hostname or url
        now = time.monotonic()
        due = self.due.get(host, now)
        if due > now:
            time.sleep(due - now)
        self.due[host] = max(now, due) + random.uniform(self.low, self.high)


def exists(url):
    """Whether url is a git repository that can be read."""
    try:
        run_tool("git", "ls-remote", url, "HEAD")
    except FetchError:
        return False
    return True


def mirror(url, copy=None, exists=exists):
    """The mirror a block of url fetches from, or None: copy (one a search
    found) or a known mirror that exists, if url is on a community host."""
    if urllib.parse.urlsplit(url).hostname not in COMMUNITY_HOSTS:
        return None
    if copy:
        return copy
    for pattern, template in KNOWN_MIRRORS:
        match = re.fullmatch(pattern, url)
        if match and exists(template.format(*match.groups())):
            return template.format(*match.groups())
    return None


def with_mirror(block, copy=None, exists=exists):
    """block with its mirror() after its url, if it has one."""
    found = block.get("mirror") or mirror(block["url"], copy, exists)
    if not found:
        return block
    settings = {}
    for key, value in block.items():
        if key != "mirror":
            settings[key] = value
        if key == "url":
            settings["mirror"] = found
    return settings


def add_mirrors(blocks, pause=None, exists=exists):
    """blocks with mirrors where they have one; each repository is looked up
    once, spaced as Pacer.of(pause)."""
    known = {}
    pacer = Pacer.of(pause)

    def cached(url):
        if url not in known:
            pacer.wait(url)
            known[url] = exists(url)
        return known[url]
    return [with_mirror(block, exists=cached) for block in blocks]


# Hosts whose repository paths ignore case: every GitLab's does, and
# discovery takes a gitlab.* host for one.
CASELESS_HOSTS = {"github.com", "gitlab.com", "codeberg.org", "invent.kde.org", "salsa.debian.org",
                  "framagit.org", "code.videolan.org"}
CASELESS_PREFIXES = ("gitlab.",)


def normal_url(repo):
    """A repository URL without scheme, credentials, trailing .git or /,
    lowercased on hosts whose paths ignore case."""
    parts = urllib.parse.urlsplit(repo)
    path = re.sub(r"(\.git)?/*$", "", parts.path)
    if parts.hostname in CASELESS_HOSTS or (parts.hostname or "").startswith(CASELESS_PREFIXES):
        path = path.lower()
    return (parts.hostname or "") + path


def identity(url, ref, template, segment, licence):
    """What a block reads, for keeping its name when it's regenerated: not
    its format, so a corrected reader keeps the name."""
    try:
        licence = normalise_licence(licence) if licence else None
    except ValueError:
        pass
    return (normal_url(url), ref or None, template or None, bool(segment), licence)


# An identity()'s licence, for a block that had any (#4110).
ANY_LICENCE = object()


def previous_names(blocks):
    """{(identity(), files): name} of loaded sources-file blocks, for Names,
    and {identity(): name} for an identity only one block has; the same
    with the licence as ANY_LICENCE, for Names.kept()."""
    previous, shared = {}, set()
    for block in blocks:
        if block.source != "git":
            continue
        key = identity(block.fetcher.settings.get("url", ""), block.fetcher.settings.get("ref"),
                       block.template, block.segment, block.licence)
        files = tuple(sorted(block.selection.mask_texts))
        for found in (key, key[:4] + (ANY_LICENCE,)):
            for entry in (found, (found, files)):
                if entry in previous:
                    shared.add(entry)
                previous[entry] = block.name
    return {key: name for key, name in previous.items() if key not in shared}


class Names(object):
    """The names blocks being written may take.

    taken are other blocks' names; previous maps the identity() of blocks
    generated before, with their files, to their names, which are kept: a
    block's name keys its imports. before are all those blocks' names
    (default previous's): blocks reading the same can share an identity.
    renamed maps a repository's normal_url() to those it had before
    (a renamed GitHub repository answers its old name), whose blocks' names
    it keeps (#4199).
    """

    def __init__(self, taken=(), previous=None, before=None, renamed=None):
        self.taken = set(taken)
        self.previous = previous or {}
        self.before = set(self.previous.values()) if before is None else set(before)
        self.renamed = renamed or {}

    def __contains__(self, name):
        return name in self.taken

    def kept(self, identity, files=None):
        """The name a block with identity, and files if given, had before, if
        it's still free. One without a licence takes the name of the one
        block that read the same with any: a generator that gives none may
        have had it added from the forge (forge_licensed(), #4110)."""
        def key(identity):
            return identity if files is None else (identity, tuple(sorted(files)))

        def named(identity):
            name = self.previous.get(key(identity))
            if name is None and identity[-1] is None:
                name = self.previous.get(key(identity[:4] + (ANY_LICENCE,)))
            return name
        if not isinstance(identity, tuple):
            name = self.previous.get(key(identity))
        else:
            name = named(identity) or next(
                (name for url in sorted(self.renamed.get(identity[0], ()))
                 for name in [named((url,) + identity[1:])] if name), None)
        return name if name and name not in self.taken else None

    def unique(self, name):
        """name, or name-2, name-3... if it's taken."""
        unique, number = name, 2
        while unique in self.taken:
            unique, number = "%s-%d" % (name, number), number + 1
        return unique

    def take(self, name):
        self.taken.add(name)

    def release(self, name):
        self.taken.discard(name)


def context(blocks, prefix):
    """(Names, covered repositories, disabled) for regenerating the blocks
    of loaded blocks whose names start with prefix.

    Those blocks keep their names and don't count as imported elsewhere.
    covered are the repositories other enabled blocks import, or read as
    their mirror; disabled maps
    the prefix's disabled blocks' names to their settings as written.
    """
    own = [block for block in blocks if block.name.startswith(prefix + "-")]
    others = [block for block in blocks if not block.name.startswith(prefix + "-")]
    disabled = {}
    for path in sorted({block.path for block in own if not block.enabled}):
        with open(path, "rb") as f:
            # A block with versions is one per version, by its name (#4124).
            written = {one.get("name"): one for entry in tomllib.load(f).get("block", [])
                       for one in _expand(dict(entry), path)}
        disabled.update((block.name, dict(written[block.name], disabled=block.disabled))
                        for block in own if not block.enabled and block.path == path)
    covered = [url for block in others if block.enabled and block.source in ("git", "svn")
               for url in (block.fetcher.settings["url"], block.mirror) if url]
    return (Names({block.name for block in others}, previous_names(own),
                  {block.name for block in own}), covered, disabled)


# What a block reads, from its sources-file settings: unchanged, a block
# needn't be checked against its repository again.
READS = ("url", "ref", "version", "files", "exclude", "format", "template", "segment",
         "languages", "licence", "licence_inferred")


def duplicates(blocks):
    """[(repository, file mask, names)] of enabled git blocks of different
    files reading the same files of one repository: Discover's jobs, one
    per file, each add a repository new to them all (#4198)."""
    readers = collections.defaultdict(list)
    for block in blocks:
        if block.enabled and block.source == "git":
            for mask in block.selection.mask_texts:
                readers[normal_url(block.fetcher.settings["url"]), mask].append(block)
    return [(url, mask, sorted({block.name for block in found}))
            for (url, mask), found in sorted(readers.items())
            if len({block.path for block in found}) > 1]


def written(blocks, prefix):
    """{name: settings as written} of loaded enabled blocks whose names start
    with prefix."""
    found = {}
    for path in sorted({block.path for block in blocks
                        if block.enabled and block.name.startswith(prefix + "-")}):
        with open(path, "rb") as f:
            entries = tomllib.load(f).get("block", [])
        found.update((entry["name"], entry) for entry in entries
                     if str(entry.get("name", "")).startswith(prefix + "-")
                     and "disabled" not in entry)
    return found


def unchanged(found, previous, skip=()):
    """(kept, rest) of found blocks: kept are those previous (written())
    has, reading the same, as written, but with found's title, and those
    named in skip as found; rest are the others, to check."""
    kept, rest = [], []
    for block in found:
        before = previous.get(block["name"])
        if block["name"] in skip:
            kept.append(block)
        elif before and all(block.get(key) == before.get(key) for key in READS):
            # A block re-added as last written may have no source or title:
            # its file's defaults gave them.
            kept.append(dict(before, **{key: block[key] for key in ("source", "title")
                                        if key in block}))
        else:
            rest.append(block)
    return kept, rest

def changes(found, previous, disabled):
    """(new, gone) since blocks were last generated: found blocks whose names
    previous (the last run's names) hasn't, and previous names neither found
    nor disabled; a disabled block is a rejected candidate."""
    names = {block["name"] for block in found}
    new = [block for block in found if block["name"] not in previous and block["name"] not in disabled]
    return new, sorted(set(previous) - names - set(disabled))


def report(found, previous, disabled, command, note=None, held=None, gone_notes=None):
    """Markdown for reviewing a regeneration: the candidates new since the
    last run, the blocks gone, each with gone_notes's notes on it if given
    (#4151), and those disabled with their reasons; note, if given, under
    the first line; held, {URL: reason}, the repositories kept as they
    already had blocks though a new candidate like them would be left out
    (#4153)."""
    new, gone = changes(found, previous, disabled)
    lines = ["Regenerated by `amagama-manage %s`: %d new, %d gone, %d disabled." % (
        command, len(new), len(gone), len(disabled))] + (["", note] if note else []) + [
        "", "Keep a new candidate, or reject it with `disabled = \"<reason>\"`: a disabled "
        "block stays disabled when the file is regenerated."]

    def section(title, items):
        if items:
            lines.extend(["", "## %s (%d)" % (title, len(items)), ""] + items)
    section("New", ["- `%s`: %s, %s (%s)" % (block["name"], block.get("title", ""),
                                            block.get("url", block.get("source", "")),
                                            ", ".join(block.get("files", []))) for block in new])
    section("Gone", ["- `%s`%s" % (name, ": " + "; ".join((gone_notes or {})[name])
                                   if (gone_notes or {}).get(name) else "")
                     for name in gone])
    if held:
        lines.extend(["", "## Kept, though new candidates like them would be left out (%d)"
                      % len(held), "", "Their blocks stay while their files are there; disable "
                      "one by hand if its project is no use any more.", ""]
                     + ["- %s: %s" % (url, reason) for url, reason in sorted(held.items())])
    section("Disabled", ["- `%s`: %s" % (name, settings.get("disabled", ""))
                         for name, settings in sorted(disabled.items())])
    return "\n".join(lines) + "\n"


def issue_summary(reports, run_url):
    """The report issue's overview: a line per file of reports, a list of
    (file name, report), with its counts or its failure; the full reports
    are the run's (#4245)."""
    lines = ["- `%s`: %s" % (name, re.sub(r"^Regenerated by `[^`]*`: ", "",
                                          text.split("\n", 1)[0]))
             for name, text in reports]
    return "\n".join(lines) + ("\n\nEach file's full report is in [the run](%s): its summary, "
                               "and the file's `regenerated-<file>` artifact.\n" % run_url)


def check_block(block):
    """Check a block's settings as the sources file would; ValueError if not."""
    settings = dict(block)
    licence = settings.pop("licence", None)
    if licence is not None:
        licence = normalise_licence(licence)
    Block(settings.pop("name"), settings.pop("title"), settings.pop("source"),
          settings.pop("version", None), licence, **settings)


def toml(blocks, header, defaults=None, generator=None):
    """blocks as sources-file text, after header's comment lines.

    generator, the command that wrote them as a list (its name, then its
    arguments), becomes the [generator] table regenerate reruns (#4104);
    defaults become the file's defaults table, left out of each block.
    """
    def value(setting):
        if isinstance(setting, dict):
            return "{%s}" % ", ".join("%s = %s" % (json.dumps(key, ensure_ascii=False), value(item))
                                      for key, item in setting.items())
        return json.dumps(setting, ensure_ascii=False)

    def settings(table):
        return ["%s = %s" % (key, value(setting)) for key, setting in table.items()]
    lines = ["# " + line if line else "#" for line in header.splitlines()]
    if generator:
        lines += ["", "[generator]"] + settings({"command": generator[0],
                                                 "arguments": list(generator[1:])})
    defaults = defaults or {}
    if defaults:
        lines += ["", "[defaults]"] + settings(defaults)
    for block in blocks:
        lines += ["", "[[block]]"]
        lines += settings({key: value for key, value in block.items()
                           if key not in defaults or defaults[key] != value})
    return "\n".join(lines) + "\n"


def with_added_languages(found, previous):
    """found with each block's languages mapping merged with the one written
    for it before (previous: written()). A code the generator didn't map was
    mapped by hand, and is kept (#4022); for a code both map, the generated
    mapping wins. So is an entry upstream has dropped since, mapping the
    code as it did."""
    merged = []
    for block in found:
        before = (previous.get(block["name"]) or {}).get("languages") or {}
        generated = block.get("languages") or {}
        added = {code: lang for code, lang in before.items() if code not in generated}
        if added:
            block = dict(block, languages=dict(sorted(dict(added, **generated).items())))
        merged.append(block)
    return merged


def declarations(url, ref):
    """The texts of the licence declarations in url's repository at ref, or
    [] if it isn't there; FetchError if it couldn't be read."""
    with declared_licences([url]) as declared:
        with clone(url, ref):
            pass
    return declared.get(normal_url(url)) or []


def forge_licensed(blocks, licences, previous=None, pause=None, declared=None):
    """blocks, each written without a licence given its repository's:
    licences maps normal_url() to what discovery.licence() gives. One
    written before (previous, by name) with a licence not inferred, set by
    hand or the forge's then, keeps it. One the forge couldn't classify,
    but read, is marked licence_inferred; one whose licence file couldn't be
    read is marked licence_unread, for with_hand_licences(). A GPL-family
    -only licence is -or-later if the project's own files say so (declared,
    default declarations(); one read per repository, Pacer.of(pause)
    apart); if they can't be read now, the block is written as if its
    licence file couldn't be, so the next run reads them. A block's name
    doesn't change (#4110)."""
    previous = previous or {}
    declared = declared or declarations
    pacer = Pacer.of(pause)
    read = {}
    found = []
    for block in blocks:
        if block.get("licence"):
            found.append(block)
            continue
        before = previous.get(block.get("name")) or {}
        if before.get("licence") and not before.get("licence_inferred"):
            found.append(dict(block, licence=before["licence"]))
            continue
        detected = licences.get(normal_url(block.get("url") or ""))
        if detected is None:
            found.append(block)
            continue
        if detected is UNREAD:
            found.append(dict(block, licence_unread=True))
            continue
        licence = detected
        if later_of(detected):
            read_url = block.get("mirror") or block["url"]
            key = (normal_url(read_url), block.get("ref"))
            if key not in read:
                pacer.wait(read_url)
                try:
                    read[key] = declared(read_url, block.get("ref"))
                except FetchError:
                    read[key] = None
            if read[key] is None:
                # Not -only, which a later run would keep as written.
                found.append(dict(block, licence_unread=True))
                continue
            licence = or_later(detected, read[key])
        block = dict(block, licence=str(licence))
        if isinstance(detected, Inferred):
            block["licence_inferred"] = True
        found.append(block)
    return found


def with_hand_licences(found, previous):
    """found with the licence written for each block before (previous:
    written()) where the generator gave none, or only an inferred one
    (licence_inferred, #4053), and it was set by hand: written without
    licence_inferred, or with it taken out once checked. A licence the forge
    detected replaces it, as a new inference replaces an old one. An
    inferred licence is kept, still marked, only when the licence file
    couldn't be read this time (a block marked licence_unread, which is
    taken out); read and giving none, the file has changed, and so may the
    licence."""
    merged = []
    for block in found:
        unread = block.get("licence_unread")
        if unread:
            block = {key: value for key, value in block.items() if key != "licence_unread"}
        before = previous.get(block["name"]) or {}
        if before.get("licence") and (block.get("licence_inferred") or not block.get("licence")):
            hand = not before.get("licence_inferred")
            if hand or unread and not block.get("licence"):
                block = with_licence(block, before["licence"], inferred=not hand)
        merged.append(block)
    return merged


def with_licence(block, licence, inferred=False):
    """block with licence, where it had one (else last), marked
    licence_inferred after it if inferred."""
    settings = {key: value for key, value in block.items() if key != "licence_inferred"}
    settings["licence"] = licence
    if inferred:
        items = list(settings.items())
        position = [key for key, _ in items].index("licence") + 1
        settings = dict(items[:position] + [("licence_inferred", True)] + items[position:])
    return settings


def with_disabled(found, disabled):
    """found with the blocks named in disabled marked so again, then those
    of disabled not found again as they were written."""
    names = {block["name"] for block in found}
    missing = [settings for name, settings in sorted(disabled.items()) if name not in names]
    return [dict({"name": block["name"], "disabled": disabled[block["name"]]["disabled"]}, **block)
            if block["name"] in disabled else block for block in found] + missing, len(missing)


# The shared repositories clone() fetches into, while shared_repositories()
# is in effect.
_STORE = contextvars.ContextVar("store", default=None)


# The repositories whose own licence declarations clone() reads, while
# declared_licences() is in effect: {normal_url(): [texts] once read}.
_DECLARED = contextvars.ContextVar("declared", default=None)
# A project's own files that may declare its licence, at its root.
DECLARATIONS = re.compile(r"(?:meson\.build|package\.json|pyproject\.toml|setup\.cfg|setup\.py"
                          r"|Cargo\.toml|[^/]+\.spec|README(?:\.[A-Za-z]+)?)", re.I)


@contextlib.contextmanager
def declared_licences(urls):
    """Let clone() read the licence declarations of urls' repositories:
    gives {normal_url(): their texts, or None if not read}."""
    token = _DECLARED.set(dict.fromkeys(normal_url(url) for url in urls))
    try:
        yield _DECLARED.get()
    finally:
        _DECLARED.reset(token)


def _declarations(directory, paths, trusted):
    """The texts of a clone's licence declarations. One that isn't text is
    left out; one that couldn't be fetched for now raises FetchError, so
    the repository counts as unread and its blocks are kept as they were."""
    texts = []
    for path in paths:
        if DECLARATIONS.fullmatch(path):
            try:
                texts.append(run_tool("git", "-C", directory, "show", "HEAD:" + path,
                                      trusted=trusted))
            except UnicodeError:
                continue
            except FetchError as e:
                if e.transient:
                    raise
    return texts


@contextlib.contextmanager
def shared_repositories(store):
    """Let clone() use the blocks' shared repositories in store (None:
    throwaway clones), so a repository a block fetches isn't downloaded again."""
    token = _STORE.set(store)
    try:
        yield
    finally:
        _STORE.reset(token)


def _paths(directory, trusted):
    return run_tool("git", "-C", directory, "ls-tree", "-r", "--name-only", "HEAD",
                    trusted=trusted).splitlines()


# What git says when a repository or branch isn't there (or, with prompts
# off, is private), rather than that it couldn't reach it.
NOT_FOUND = re.compile(r"not found|does not appear to be a git repository|"
                       r"terminal prompts disabled|returned error: 40[134]\b|"
                       r"couldn't find remote ref|could not find remote branch", re.I)
# What git ls-tree says in a clone of a repository with no commits.
NO_COMMITS = re.compile(r"not a valid object name HEAD", re.I)


@contextlib.contextmanager
def clone(url, ref):
    """(directory, file paths) of a clone of url at ref (None: its default
    branch), or None if the repository or ref isn't there; FetchError if it
    couldn't be read (a timeout, a server error). Only the trees
    are downloaded; a file's contents come when it's read. In a shared
    repository if shared_repositories() gives a store; a throwaway clone if
    not, or if that fails."""
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        directory = os.path.join(tmp, "repo")
        paths, trusted = None, directory
        if _STORE.get():
            git = Git(dict({"url": url}, **({"ref": ref} if ref else {})))
            git.store = _STORE.get()
            try:
                trusted = stack.enter_context(git.worktree(directory))
                paths = _paths(directory, trusted)
            except FetchError:
                trusted = directory
                stack.close()
                shutil.rmtree(directory, ignore_errors=True)
        if paths is None:
            args = ["clone", "--quiet", "--depth", "1", "--filter=blob:none", "--no-checkout"]
            if ref:
                args += ["--branch", ref]
            try:
                run_tool("git", *(args + [url, directory]))
            except FetchError as e:
                if not NOT_FOUND.search(str(e)):
                    raise
                yield None
                return
            try:
                paths = _paths(directory, directory)
            except FetchError as e:
                # A repository with no commits has nothing to read.
                if not NO_COMMITS.search(str(e)):
                    raise
                yield None
                return
        declared = _DECLARED.get()
        if declared is not None and declared.get(normal_url(url), ()) is None:
            declared[normal_url(url)] = _declarations(directory, paths, trusted)
        yield directory, paths


def tree(url, ref):
    """The file paths of url at ref, or None; see clone()."""
    with clone(url, ref) as cloned:
        return cloned and cloned[1]


def matches(mask, path, names=()):
    """Whether a filemask matches path, its {lang} taking names too (a
    block's languages table); a mask that isn't valid matches nothing."""
    try:
        return bool(compile_mask(mask, names=names).match(path))
    except ValueError:
        return False


def has_template(template, paths):
    try:
        mask = compile_mask(template, allow_lang=False)
    except ValueError:
        return False
    return any(mask.match(path) for path in paths)


def matching(masks, paths, template=None, sources=(), names=()):
    """The masks matching a translation among paths: not the template, nor
    one of sources (bilingual source files); none if template isn't among
    them. Their {lang} takes names too (a block's languages table)."""
    if template:
        try:
            template_mask = compile_mask(template, allow_lang=False)
        except ValueError:
            return []
        if not any(template_mask.match(path) for path in paths):
            return []
        paths = [path for path in paths if not template_mask.match(path)]
    sources = set(sources)
    return sorted(mask for mask in masks
                  if any(matches(mask, path, names) for path in paths if path not in sources))


# Files a block's check reads at most, spread over its files.
EMPTY_SAMPLE = 100


def checkout_only(directory, paths):
    """Check out only paths in a clone made without a checkout. A partial
    clone fetches them in one request; checking out paths by name would
    fetch them one at a time."""
    patterns = ["/" + re.sub(r"([*?\[\\])", r"\\\1", path) for path in paths]
    run_tool("git", "-C", directory, "sparse-checkout", "set", "--no-cone", *patterns,
             trusted=directory)
    run_tool("git", "-C", directory, "checkout", "--quiet", "HEAD", trusted=directory)


def _store(directory, path, format):
    """The store of a checked-out path, or None if it can't be read."""
    try:
        return open_store(os.path.join(directory, path), format)
    except Exception:
        return None


def _has_translations(store, monolingual):
    if store is None:
        return False
    if monolingual:
        return any(text(unit) for unit in store.units)
    return any(not unit.isheader() and unit.istranslated() for unit in store.units)


def _translated(store, monolingual):
    """The translated units of a store (None counts none): in a monolingual
    file, those with text; else those translated, not fuzzy."""
    if store is None:
        return 0
    if monolingual:
        return sum(1 for unit in store.units if text(unit))
    return sum(1 for unit in store.units if not unit.isheader() and unit.istranslated())


def _templates(template, paths):
    """The paths template names: itself, or those it matches if it's a
    pattern, as the fetcher matches one per file (#4189)."""
    if not re.search(r"[*?\[]", template):
        return [template]
    try:
        mask = compile_mask(template, allow_lang=False)
    except ValueError:
        return []
    return [path for path in paths if mask.match(path)]


def _empty(block, directory, paths, min_units=None):
    """Why block would import nothing, or too little: None if it wouldn't.
    With min_units, the translated units of the files read (a sample of at
    most EMPTY_SAMPLE, spread over them) are counted and scaled to all of
    them from those that could be parsed; a block with fewer is left out
    (#4112)."""
    format = block.get("format")
    template = block.get("template")
    templates = set(_templates(template, paths)) if template else set()
    # The files the fetcher would select: excludes too (#4189).
    selection = Selection(block["files"], block.get("exclude"), block.get("languages") or ())
    files = [path for path in paths if path not in templates and selection.selects(path)]
    sample = files[::-(-len(files) // EMPTY_SAMPLE)] if files else []
    # A pattern pairs only with translations: without any, that's the reason.
    if template and (sample or templates == {template}):
        # A pattern's are those the sampled files pair with, as the fetcher
        # pairs them (template_for()): one with units elsewhere would pair
        # with none of them (#4189).
        if templates != {template}:
            read = sorted({fill(template, match) for match in map(selection.match, sample)
                           if match})
        else:
            read = [template]
        if read:
            checkout_only(directory, read)
        if not any(_has_translations(_store(directory, path, format), True) for path in read):
            return "template has no units"
    if not sample:
        return "no translations"
    checkout_only(directory, sample)
    monolingual = is_monolingual(format)
    if min_units:
        # Scaled from the files that could be parsed: a broken one isn't
        # an empty one.
        units = parsed = 0
        for path in sample:
            # One store at a time: only the counts are kept.
            store = _store(directory, path, format)
            if store is not None:
                parsed += 1
                units += _translated(store, monolingual)
        if units and units * len(files) // parsed < min_units:
            return "fewer than %d translated units" % min_units
        if units:
            return None
    elif any(_has_translations(_store(directory, path, format), monolingual) for path in sample):
        return None
    return "no translations" if len(sample) == len(files) else \
        "no translations in %d of its files" % len(sample)


def evaluate(found, previous, disabled=(), pause=None, clone=clone, mirrors=True, min_units=None):
    """(blocks, problems) of a generator's found blocks, in found's order
    (#4106): those reading as last written (previous, written()), or
    disabled, as written (unchanged()); the others with their mirrors
    (unless mirrors is false: the generator has added them) and as their
    repositories have them now (check()); one whose repository couldn't be
    read as last written, or as found if it's new. min_units is check()'s."""
    order = {block["name"]: position for position, block in enumerate(found)}
    kept, rest = unchanged(found, previous, disabled)
    if mirrors:
        rest = add_mirrors(rest, pause)
    unread = []
    checked, problems = check(rest, pause, clone, unread, min_units)
    checked = [previous.get(block["name"], block) if block["name"] in unread else block
               for block in checked]
    return sorted(kept + checked, key=lambda block: order[block["name"]]), problems


def check(blocks, pause=None, clone=clone, unread=None, min_units=None):
    """(blocks, problems): blocks as their repositories have them now, that
    would import something; problems counts the rest by reason.

    A generator's data can be out of date. A missing branch falls back to
    the default branch; masks matching nothing are dropped; a block left
    with none, or whose template is missing, is left out. Then a block's
    template and files are read until one has a translation, at most
    EMPTY_SAMPLE files spread over its files; one whose files can't be read
    is kept, and so are the blocks of a repository that couldn't be read at
    all, their names added to unread if given. With min_units, a block whose
    files read hold fewer translated units, scaled to all its files, is left
    out too (_empty(), #4112). One clone per repository and ref, through a
    block's mirror if it has one, spaced as Pacer.of(pause).
    """
    pacer = Pacer.of(pause)
    groups, problems, seen, kept = {}, {}, set(), {}
    for position, block in enumerate(blocks):
        # A mirror spares a community host the clone, as fetches do.
        groups.setdefault((block.get("mirror") or block["url"], block.get("ref")),
                          []).append(position)

    def problem(reason):
        problems[reason] = problems.get(reason, 0) + 1

    with contextlib.ExitStack() as defaults:
        # Default branches stay open: refs that are gone share one.
        default = {}

        def default_branch(url):
            if url not in default:
                pacer.wait(url)
                default[url] = defaults.enter_context(clone(url, None))
            return default[url]

        for (url, ref), positions in groups.items():
            if ref:
                pacer.wait(url)
            with contextlib.ExitStack() as stack:
                try:
                    cloned = stack.enter_context(clone(url, ref)) if ref else None
                    used = ref
                    if cloned is None:
                        used, cloned = None, default_branch(url)
                except FetchError:
                    for position in positions:
                        problem("repository not read, kept as it was")
                        kept[position] = blocks[position]
                        if unread is not None:
                            unread.append(blocks[position]["name"])
                    continue
                if cloned is None:
                    for _ in positions:
                        problem("repository or branch not found")
                    continue
                directory, paths = cloned
                for position in positions:
                    block = blocks[position]
                    template = block.get("template")
                    present = set(matching(block["files"], paths, template,
                                           names=block.get("languages") or ()))
                    masks = [mask for mask in block["files"] if mask in present]
                    key = (url, used, tuple(masks), template)
                    if not masks or key in seen:
                        problem("duplicate after branch fallback" if masks else "filemask matches nothing")
                        continue
                    seen.add(key)
                    block = dict(block, files=masks)
                    block["sparse"] = sparse_patterns(masks, template)
                    if used != block.get("ref"):
                        problem("branch gone, default branch used")
                        block.pop("ref", None)
                        block.pop("version", None)
                    try:
                        reason = _empty(block, directory, paths, min_units)
                    except FetchError:
                        # Its files couldn't be read now: as a repository
                        # that couldn't be (#4106).
                        reason = None
                        problem("files not read, kept as it was")
                        if unread is not None:
                            unread.append(block["name"])
                    if reason:
                        problem(reason)
                        continue
                    kept[position] = block
    return [kept[position] for position in sorted(kept)], problems
