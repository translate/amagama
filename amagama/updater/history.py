#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Every committed version of a git block's translation files (#4113).

A git block with ``history = "every-commit"`` imports, for each of its
files, every translation any commit of its ref has held, not only the
last: a translation changed, made fuzzy or removed since, and a file
deleted since, are kept. Each file's versions are read oldest first, and a
later translation of the same source and context replaces an earlier one.

The history comes from a repository of the ref's commits and trees,
without file contents, kept beside the shared repositories (or a
throwaway one); only the versions of the block's files are downloaded,
in batches, and a refetch downloads only what's new.
"""

import contextlib
import logging
import os
import shutil
import subprocess
import tempfile

from translate.misc.multistring import multistring
from translate.storage import po

from amagama.updater.fetchers import FetchError, inside, tool_env

# The values history may have.
EVERY_COMMIT = "every-commit"
HISTORIES = (EVERY_COMMIT,)

# Blob ids asked for in one fetch: command-line arguments.
BATCH = 1000


def repository_path(git, store=None):
    """Where git's history repository is kept (in store, default git's):
    beside its shared repository, or None for a throwaway one."""
    if (store or git.store) is None:
        return None
    return git.repository(store)[:-len(".git")] + ".history.git"


@contextlib.contextmanager
def history_repository(git):
    """(repository, commit): a repository of the commits and trees of git's
    ref, without blobs, and the commit fetched."""
    path = repository_path(git)
    with contextlib.ExitStack() as stack:
        if path is None:
            path = os.path.join(stack.enter_context(tempfile.TemporaryDirectory()), "history.git")
        url = git.source or git.settings["url"]
        ref = git.settings.get("ref", "HEAD")
        try:
            made = git._git("--git-dir", path, "config", "--local",
                            "remote.origin.partialclonefilter", clone=path)
        except FetchError:
            made = False
        if not made:
            # As Git.worktree() sets up its repository: set up once the
            # setting written last is there, else (a run stopped part way)
            # started again.
            shutil.rmtree(path, ignore_errors=True)
            os.makedirs(path)
            git._git("init", "--quiet", "--bare", path, clone=path)
            git._git("-C", path, "remote", "add", "origin", url, clone=path)
            git._git("-C", path, "config", "remote.origin.promisor", "true", clone=path)
            git._git("-C", path, "config", "remote.origin.partialclonefilter", "blob:none",
                     clone=path)
        git._git("-C", path, "remote", "set-url", "origin", url, clone=path)
        local = "refs/fetched/" + ref
        git._git("-C", path, "fetch", "--quiet", "--no-tags", "--filter=blob:none", "origin",
                 "+%s:%s" % (ref, local), clone=path)
        commit = git._git("-C", path, "rev-parse", local, clone=path).strip()
        yield path, commit


def _records(repository, *args):
    """The NUL-separated records of a git command's output, read as it
    comes, as bytes."""
    process = subprocess.Popen(("git", "-C", repository) + args, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env=tool_env(repository),
                               cwd=tempfile.gettempdir())
    pending = b""
    try:
        while True:
            chunk = process.stdout.read(1 << 16)
            if not chunk:
                break
            pending += chunk
            *records, pending = pending.split(b"\0")
            yield from records
        if pending:
            yield pending
    finally:
        process.stdout.close()
        error = process.stderr.read().decode("utf-8", "replace")
        process.stderr.close()
        if process.wait() != 0:
            raise FetchError("git %s: %s" % (args[0], error.strip()))


def file_versions(repository, commit, wanted):
    """{path: [blob id, ...]}, oldest first, of each file wanted(path) that
    a commit of commit's history added or changed, a merge's resolution
    included (-m). Ids are 20 bytes."""
    versions = {}
    records = _records(repository, "log", "--reverse", "--no-renames", "--raw", "--no-abbrev",
                       "-m", "-z", "--format=", commit)
    for record in records:
        # ":old-mode new-mode old-id new-id status", then the path.
        record = record.lstrip(b"\n")
        if not record.startswith(b":"):
            continue
        fields = record.split()
        path = next(records, b"").decode("utf-8", "surrogateescape")
        if len(fields) < 5 or fields[4][:1] not in (b"A", b"M") or not wanted(path):
            continue
        blob = bytes.fromhex(fields[3].decode("ascii"))
        found = versions.setdefault(path, [])
        if not found or found[-1] != blob:
            found.append(blob)
    return versions


def present_blobs(repository):
    """The ids of the blobs repository has, as 20 bytes."""
    present = set()
    for line in run_lines(repository, "cat-file", "--batch-all-objects",
                          "--batch-check=%(objecttype) %(objectname)"):
        kind, _, name = line.partition(" ")
        if kind == "blob":
            present.add(bytes.fromhex(name))
    return present


def run_lines(repository, *args):
    """A git command's output lines, read as they come."""
    process = subprocess.Popen(("git", "-C", repository) + args, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=tool_env(repository),
                               cwd=tempfile.gettempdir(), text=True)
    try:
        for line in process.stdout:
            yield line.rstrip("\n")
    finally:
        process.stdout.close()
        if process.wait() != 0:
            raise FetchError("git %s failed" % args[0])


def fetch_blobs(git, repository, blobs):
    """Download blobs (20-byte ids) repository lacks, BATCH at a time."""
    blobs = sorted(blobs)
    for start in range(0, len(blobs), BATCH):
        git._git("-C", repository, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "--quiet",
                 "--no-tags", "--no-write-fetch-head", "--recurse-submodules=no",
                 "--filter=blob:none", "origin",
                 *(blob.hex() for blob in blobs[start:start + BATCH]), clone=repository)


class BlobReader(object):
    """Blobs' contents from repository, through one git cat-file."""

    def __init__(self, repository):
        self.process = subprocess.Popen(
            ("git", "-C", repository, "cat-file", "--batch"), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=tool_env(repository),
            cwd=tempfile.gettempdir())

    def read(self, blob):
        self.process.stdin.write(blob.hex().encode("ascii") + b"\n")
        self.process.stdin.flush()
        header = self.process.stdout.readline().split()
        if len(header) != 3:
            raise FetchError("git cat-file: %s missing" % blob.hex())
        data = self.process.stdout.read(int(header[2]))
        self.process.stdout.read(1)
        return data

    def close(self):
        self.process.stdin.close()
        self.process.stdout.close()
        self.process.wait()


def _key(unit):
    source = tuple(unit.source.strings) if unit.hasplural() else (str(unit.source),)
    return unit.getcontext() or "", source


def merged(versions):
    """A PO file of every translation, not fuzzy, the PO files versions
    (their bytes, oldest first) hold, a later one replacing an earlier of
    the same source and context; None if there are none. A version that
    can't be parsed is skipped. The header's language and plural forms are
    the last parsed version's."""
    translations, header = {}, None
    for data in versions:
        try:
            store = po.pofile.parsestring(data)
        except Exception:
            continue
        header = store.parseheader()
        for unit in store.units:
            if unit.isheader() or unit.isobsolete() or not unit.istranslated():
                continue
            key = _key(unit)
            # Kept as text: a unit would keep its whole store alive.
            translations.pop(key, None)
            translations[key] = list(unit.target.strings) if unit.hasplural() else \
                [str(unit.target)]
    if not translations:
        return None
    out = po.pofile()
    out.init_headers(charset="UTF-8", encoding="8bit")
    fields = {name.replace("-", "_"): header[name] for name in ("Language", "Plural-Forms")
              if header and header.get(name)}
    if fields:
        out.updateheader(add=True, **fields)
    for (context, source), target in translations.items():
        unit = out.UnitClass(multistring(list(source)))
        unit.target = multistring(target)
        if context:
            unit.setcontext(context)
        out.addunit(unit)
    return bytes(out)


def _target(dest, path):
    """The file to write path to in dest, its directories made, refusing a
    directory that is a link (a repository's, checked out); a link at the
    file itself is removed, not followed. None if path can't be written."""
    inside(dest, path)
    parts = path.split("/")
    current = os.path.realpath(dest)
    for part in parts[:-1]:
        current = os.path.join(current, part)
        if os.path.islink(current):
            return None
        if not os.path.isdir(current):
            if os.path.lexists(current):
                return None
            os.mkdir(current)
    target = os.path.join(current, parts[-1])
    if os.path.islink(target) or os.path.isfile(target):
        os.remove(target)
    elif os.path.lexists(target):
        return None
    return target


def harvest(git, dest, wanted):
    """Write into dest, at its path, each file wanted(path) of git's ref's
    history merged from all its versions (merged()); one with no
    translation isn't written. Gives the paths written."""
    with history_repository(git) as (repository, commit):
        versions = file_versions(repository, commit, wanted)
        missing = {blob for found in versions.values() for blob in found} - \
            present_blobs(repository)
        if missing:
            logging.info("%s: downloading %d file versions", git.settings["url"], len(missing))
            fetch_blobs(git, repository, missing)
        reader = BlobReader(repository)
        written = []
        try:
            for path in sorted(versions):
                data = merged(reader.read(blob) for blob in versions[path])
                if data is None:
                    continue
                target = _target(dest, path)
                if target is None:
                    logging.warning("%s: %s not written: a link or not a file in the fetch",
                                    git.settings["url"], path)
                    continue
                # A new file, never through a link.
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), 0o644)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                written.append(path)
        finally:
            reader.close()
        return written
